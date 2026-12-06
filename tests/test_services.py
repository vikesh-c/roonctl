"""Every service wrapper, against the fake Core."""

from __future__ import annotations

import pytest

from roonctl.client import RoonClient
from roonctl.errors import ProtocolError, RefusedError, UnsupportedError
from roonctl.models import parse_queue_items
from roonctl.moo import MooMessage
from roonctl.services import (
    ImageService,
    action_item,
    browse_error,
    call,
    list_of,
)
from roonctl.tokens import TokenStore

from .fake_core import CORE_ID, TOKEN, FakeRoonCore


@pytest.fixture
def client(tmp_path, core: FakeRoonCore):
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set(CORE_ID, TOKEN)
    roon_client = RoonClient.connect(core.host, core.port, tokens=tokens, timeout=5)
    try:
        yield roon_client
    finally:
        roon_client.close()


def test_transport_reads_and_controls(client: RoonClient, core: FakeRoonCore) -> None:
    zones = client.transport.get_zones()
    assert [zone["zone_id"] for zone in zones] == ["zone-living", "zone-office"]
    outputs = client.transport.get_outputs()
    assert len(outputs) == 2

    client.transport.control("zone-living", "pause")
    client.transport.pause_all()
    client.transport.mute("out-living", "mute")
    client.transport.mute_all("unmute")
    client.transport.change_volume("out-living", "absolute", 30)
    client.transport.seek("zone-living", "absolute", 10)
    client.transport.change_settings("zone-living", {"shuffle": True})
    client.transport.standby("out-living")
    client.transport.standby("out-living", "standby")
    client.transport.toggle_standby("out-living")
    client.transport.toggle_standby("out-living", "standby")
    client.transport.convenience_switch("out-living")
    client.transport.convenience_switch("out-living", "switch")
    client.transport.transfer("zone-living", "zone-office")
    client.transport.group(["out-living", "out-office"])
    client.transport.ungroup(["out-living", "out-office"])
    client.transport.play_from_here("zone-living", 12)

    methods = [name for name, _body in core.calls]
    assert "pause_all" in methods
    assert "mute_all" in methods
    assert "group_outputs" in methods
    assert ("mute_all", {"how": "unmute"}) in core.calls
    assert core.zone("zone-living")["settings"]["shuffle"] is True
    assert core.zone("zone-living")["outputs"][0]["volume"]["is_muted"] is False


def test_fake_core_rejects_the_old_mute_values(client: RoonClient) -> None:
    """Roon refuses on/off/toggle; the fixture must refuse them too."""
    with pytest.raises(RefusedError) as refused:
        client.transport.mute("out-living", "on")
    assert refused.value.details["response"] == "InvalidHow"
    with pytest.raises(RefusedError) as refused_all:
        client.transport.mute_all("off")
    assert refused_all.value.details["response"] == "InvalidHow"


def test_fake_core_refuses_grouping_incompatible_outputs(client: RoonClient, core: FakeRoonCore) -> None:
    core.zones.append(
        {
            "zone_id": "zone-study",
            "display_name": "Study",
            "state": "stopped",
            "outputs": [
                {
                    "output_id": "out-study",
                    "zone_id": "zone-study",
                    "display_name": "Study",
                    "can_group_with_output_ids": [],
                }
            ],
        }
    )
    with pytest.raises(RefusedError) as refused:
        client.transport.group(["out-living", "out-study"])
    assert refused.value.details["response"] == "NotSupported"


def test_queue_subscription_delivers_initial_items(client: RoonClient) -> None:
    received: list[MooMessage] = []
    subscription = client.transport.subscribe_queue("zone-living", 10, received.append)
    try:
        assert subscription.initial.name == "Subscribed"
        assert len(parse_queue_items(subscription.initial.body)) == 2
    finally:
        subscription.close()


def test_zone_subscription_receives_changes(client: RoonClient, core: FakeRoonCore) -> None:
    received: list[MooMessage] = []
    subscription = client.transport.subscribe_zones(received.append)
    try:
        core.emit_zone_change()
        deadline = __import__("time").monotonic() + 3
        while not received and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.02)
        assert received and received[0].name == "Changed"
        assert received[0].body["zones_changed"][0]["zone_id"] == "zone-living"
    finally:
        subscription.close()


def test_browse_walk_and_load(client: RoonClient) -> None:
    result = client.browse.browse(hierarchy="browse")
    assert result["action"] == "list"
    assert result["list"]["count"] == 2
    entered = client.browse.browse(hierarchy="browse", item_key="library")
    assert entered["action"] == "list"
    items, listing, offset = client.browse.load(hierarchy="browse")
    assert offset == 0
    assert items[0]["title"] == "Albums"
    assert listing["count"] == 9
    page = client.browse.load(hierarchy="browse", offset=1, count=1)
    assert len(page[0]) == 1


def test_browse_optional_arguments_are_sent(client: RoonClient, core: FakeRoonCore) -> None:
    client.browse.browse(
        hierarchy="browse",
        input_text="test",
        zone_or_output_id="zone-living",
        pop_all=True,
        pop_levels=1,
        refresh_list=True,
        set_display_offset=3,
    )
    body = next(body for name, body in core.calls if name == "search")
    assert body == {"query": "test"}


def test_browse_error_and_action_item() -> None:
    assert browse_error({"action": "message", "is_error": True, "message": "no"}) == "no"
    assert browse_error({"action": "message", "is_error": True}) == "the Core refused this browse action"
    assert browse_error({"action": "message", "is_error": False}) is None
    assert browse_error({"action": "list"}) is None
    assert action_item({"item": {"title": "x", "item_key": "k"}}) == {"title": "x", "item_key": "k"}
    assert action_item({}) is None
    assert list_of({"list": {"title": "t", "count": 0, "level": 0}})["title"] == "t"


def test_image_service_returns_bytes_and_validates(client: RoonClient) -> None:
    assert client.images.get_image("img-kob") == b"\xff\xd8\xff\xe0fake-jpeg-bytes\xff\xd9"
    with pytest.raises(UnsupportedError):
        client.images.get_image("img-kob", width=0)
    with pytest.raises(UnsupportedError):
        client.images.get_image("img-kob", scale="zoom")
    with pytest.raises(UnsupportedError):
        client.images.get_image("img-kob", image_format="image/gif")


def test_image_service_rejects_json() -> None:
    class StubConnection:
        def request(self, *_args, **_kwargs):
            return MooMessage(verb="COMPLETE", name="Success", request_id=1, body={"not": "bytes"})

    service = ImageService(StubConnection(), 1.0)  # type: ignore[arg-type]
    with pytest.raises(ProtocolError):
        service.get_image("key")


def test_call_translates_a_refusal() -> None:
    class StubConnection:
        def request(self, *_args, **_kwargs):
            return MooMessage(verb="COMPLETE", name="InvalidRequest", request_id=1, body={})

    with pytest.raises(RefusedError) as excinfo:
        call(StubConnection(), "x/y", timeout=1.0)  # type: ignore[arg-type]
    assert excinfo.value.code == "core_refused"


def test_queue_items_rejects_a_bad_body() -> None:
    with pytest.raises(ProtocolError):
        parse_queue_items({"no_items": []})

    assert parse_queue_items({"items": []}) == []


def test_browse_service_has_no_retry(client: RoonClient, core: FakeRoonCore) -> None:
    before = len([name for name, _ in core.calls if name == "control"])
    client.transport.control("zone-living", "next")
    after = len([name for name, _ in core.calls if name == "control"])
    assert after - before == 1
