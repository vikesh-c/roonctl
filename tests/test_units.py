"""Unit tests for discovery, volume maths, resolution and config."""

from __future__ import annotations

from pathlib import Path

import pytest

from roonctl.config import CoreConfig, ProfileConfig, Settings, dumps, load, save
from roonctl.errors import AmbiguousError, NotFoundError, UsageError
from roonctl.resolve import match_one, resolve_zone
from roonctl.sood import (
    ROON_WS_PORT,
    SOOD_MULTICAST_IP,
    SOOD_PORT,
    SOOD_VERSION,
    CoreAnnouncement,
    decode_packet,
    encode_query,
)
from roonctl.volume import (
    percent_to_raw,
    plan_absolute,
    plan_relative,
    plan_step,
    raw_to_percent,
    relative_raw,
    volume_percent,
)


def test_sood_query_header_and_roundtrip() -> None:
    query = encode_query("abc")
    assert query[:4] == b"SOOD"
    assert query[4:6] == bytes([SOOD_VERSION, ord("Q")])
    assert SOOD_PORT == 9003
    assert SOOD_MULTICAST_IP == "239.255.90.90"


def _sood_reply(props: dict[str, str | None]) -> bytes:
    packet = bytearray(b"SOOD")
    packet.append(SOOD_VERSION)
    packet.extend(b"R")
    for key, value in props.items():
        key_bytes = key.encode()
        packet.append(len(key_bytes))
        packet.extend(key_bytes)
        if value is None:
            packet.extend((65535).to_bytes(2, "big"))
            continue
        value_bytes = value.encode()
        packet.extend(len(value_bytes).to_bytes(2, "big"))
        packet.extend(value_bytes)
    return bytes(packet)


def test_sood_reply_decodes_core_identity() -> None:
    packet = _sood_reply(
        {
            "unique_id": "u1",
            "display_name": "Roon Core",
            "display_version": "2.75",
            "core_id": "c1",
            "service_id": "00720724-5143-4a9b-abac-0e50cba674bb",
            "http_port": "9100",
        }
    )
    announcement = decode_packet(packet, ("192.168.1.2", 1234))
    assert announcement is not None
    assert announcement.host == "192.168.1.2"
    assert announcement.port == ROON_WS_PORT
    assert announcement.http_port == 9100
    assert announcement.display_name == "Roon Core"


def test_sood_reply_rejects_a_reply_address_that_contradicts_the_source() -> None:
    packet = _sood_reply({"http_port": "9100", "_replyaddr": "10.0.0.5", "display_name": "Core"})
    assert decode_packet(packet, ("192.168.1.2", 1234)) is None
    # With no UDP source there is nothing to contradict; the packet's own address is used.
    announcement = decode_packet(packet)
    assert announcement is not None
    assert announcement.host == "10.0.0.5"


def test_sood_rejects_other_services_and_malformed_packets() -> None:
    assert decode_packet(_sood_reply({"service_id": "other", "http_port": "9100"})) is None
    assert decode_packet(b"nope") is None
    assert decode_packet(_sood_reply({"display_name": "no port"})) is None


def test_sood_null_value_survives() -> None:
    packet = _sood_reply({"http_port": "9100", "display_name": None})
    announcement = decode_packet(packet, ("10.0.0.5", 1))
    assert announcement is not None
    assert announcement.display_name == "10.0.0.5"


def test_announcement_to_dict() -> None:
    data = CoreAnnouncement(
        host="h",
        port=1,
        display_name="n",
        display_version="v",
        unique_id="u",
        core_id="c",
        service_id="s",
        http_port=9100,
    ).to_dict()
    assert data == {
        "host": "h",
        "port": 1,
        "display_name": "n",
        "display_version": "v",
        "unique_id": "u",
        "core_id": "c",
        "http_port": 9100,
    }


def test_volume_number_scale() -> None:
    volume = {"type": "number", "min": 0, "max": 100, "value": 42, "step": 1}
    assert raw_to_percent(volume) == 42
    assert percent_to_raw(volume, 42) == 42


def test_volume_db_scale() -> None:
    volume = {"type": "db", "min": -80, "max": 0, "value": -20, "step": 0.5}
    assert raw_to_percent(volume) == 75
    assert percent_to_raw(volume, 75) == -20


def test_volume_snaps_to_native_step() -> None:
    volume = {"type": "number", "min": 0, "max": 100, "value": 0, "step": 5}
    assert percent_to_raw(volume, 42) == 40
    assert percent_to_raw(volume, 43) == 45


def test_volume_percent_missing_range() -> None:
    assert raw_to_percent({"type": "incremental"}) is None
    assert volume_percent({"output_id": "x"}) is None


def test_relative_raw_rounds_to_at_least_one_step() -> None:
    volume = {"type": "number", "min": 0, "max": 100, "value": 50, "step": 2}
    assert relative_raw(volume, 1) == 2


def test_plan_absolute_and_relative() -> None:
    output = {
        "output_id": "o",
        "display_name": "O",
        "volume": {"type": "number", "min": 0, "max": 100, "value": 50, "step": 1},
    }
    absolute = plan_absolute(output, 25)
    assert absolute.how == "absolute"
    assert absolute.value == 25
    assert absolute.before_percent == 50
    relative = plan_relative(output, -10)
    assert relative.how == "relative"
    assert relative.value == -10
    assert relative.target_percent == 40
    step = plan_step(output, 2)
    assert step.how == "relative_step"
    assert step.value == 2


@pytest.mark.parametrize(
    ("step", "value", "delta", "sent", "target"),
    [
        # The Core snaps a relative move to its native step; the plan reports what the
        # snapped move leaves behind, not the unsnapped request.
        (5, 50, 1, 5, 55),
        (5, 50, -1, -5, 45),
        (5, 50, 7, 5, 55),
        (5, 97, 10, 10, 100),
        (5, 3, -10, -10, 0),
        (1, 50, 1, 1, 51),
        (1, 50, -1, -1, 49),
        (1, 50, 0.4, 1, 51),
    ],
)
def test_plan_relative_reports_the_snapped_target(
    step: int, value: float, delta: float, sent: float, target: int
) -> None:
    output = {
        "output_id": "o",
        "display_name": "O",
        "volume": {"type": "number", "min": 0, "max": 100, "value": value, "step": step},
    }
    plan = plan_relative(output, delta)
    assert plan.value == sent
    assert plan.target_percent == target


@pytest.mark.parametrize(
    ("step", "percent", "sent", "target"),
    [
        (5, 42.4, 40, 40),
        (5, 43, 45, 45),
        (5, 100.4, 100, 100),
        (1, 25, 25, 25),
    ],
)
def test_plan_absolute_reports_the_snapped_target(step: int, percent: float, sent: float, target: int) -> None:
    output = {
        "output_id": "o",
        "display_name": "O",
        "volume": {"type": "number", "min": 0, "max": 100, "value": 50, "step": step},
    }
    plan = plan_absolute(output, percent)
    assert plan.value == sent
    assert plan.target_percent == target


def test_plan_relative_on_a_db_scale_reports_the_snapped_target() -> None:
    output = {
        "output_id": "o",
        "display_name": "O",
        "volume": {"type": "db", "min": -80, "max": 0, "value": -20, "step": 0.5},
    }
    plan = plan_relative(output, 5)
    assert plan.value == 4
    assert plan.before_percent == 75
    assert plan.target_percent == 80


def test_zone_resolution_by_id_name_and_output() -> None:
    zones = [
        {
            "zone_id": "z1",
            "display_name": "Office",
            "outputs": [{"output_id": "o1", "display_name": "Office Speaker"}],
        },
        {
            "zone_id": "z2",
            "display_name": "Zone One",
            "outputs": [{"output_id": "o2", "display_name": "Zone One"}],
        },
    ]
    assert resolve_zone(zones, "z1").zone_id == "z1"
    assert resolve_zone(zones, "office").zone_id == "z1"
    assert resolve_zone(zones, "Office Speaker").zone_id == "z1"
    assert resolve_zone(zones, "Zone One").zone_id == "z2"


def test_zone_resolution_folds_typographic_characters() -> None:
    zones = [
        {"zone_id": "z1", "display_name": "Guest's room speaker", "outputs": []},
        {"zone_id": "z2", "display_name": "Zone One\u2013Room", "outputs": []},
    ]
    assert resolve_zone(zones, "Guest\u2019s room speaker").zone_id == "z1"
    assert resolve_zone(zones, "Zone One-Room").zone_id == "z2"


def test_match_one_folds_nbsp_and_dashes() -> None:
    items = [{"title": "We No Speak\xa0Americano"}, {"title": "The Chain \u2013 2001 Remaster"}]
    first, how = match_one(
        "We No Speak Americano",
        items,
        key=lambda item: item["title"],
        kind="item",
        describe=lambda item: {"title": item["title"]},
    )
    assert how == "exact"
    assert first["title"].startswith("We No Speak")
    second, how = match_one(
        "The Chain - 2001 Remaster",
        items,
        key=lambda item: item["title"],
        kind="item",
        describe=lambda item: {"title": item["title"]},
    )
    assert how == "exact"
    assert second["title"].startswith("The Chain")


def test_zone_resolution_is_ambiguous_with_two_matches() -> None:
    zones = [
        {"zone_id": "z1", "display_name": "Zone One", "outputs": []},
        {"zone_id": "z2", "display_name": "Zone One Upstairs", "outputs": []},
    ]
    with pytest.raises(AmbiguousError) as excinfo:
        resolve_zone(zones, "one")
    assert excinfo.value.code == "ambiguous_zone"
    assert len(excinfo.value.to_dict()["details"]["candidates"]) == 2


def test_zone_resolution_not_found() -> None:
    with pytest.raises(NotFoundError):
        resolve_zone([], "anything")


def test_zone_resolution_rejects_empty_query() -> None:
    with pytest.raises(UsageError):
        resolve_zone([{"zone_id": "z"}], "  ")


def test_config_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    settings = Settings(
        path=path,
        default_core="main",
        default_profile="evening",
        timeout=12.5,
        cores={"main": CoreConfig(name="main", host="10.0.0.5", port=9330)},
        profiles={"evening": ProfileConfig(name="evening", core="main", zone="Office", volume_step=3)},
    )
    save(settings)
    loaded = load(path)
    assert loaded.default_core == "main"
    assert loaded.default_profile == "evening"
    assert loaded.timeout == 12.5
    assert loaded.cores["main"].host == "10.0.0.5"
    assert loaded.profiles["evening"].volume_step == 3


def test_config_resolve_core_precedence(tmp_path: Path) -> None:
    settings = Settings(
        path=tmp_path / "config.toml",
        default_core="main",
        cores={"main": CoreConfig(name="main", host="10.0.0.5", port=9330)},
    )
    assert settings.resolve_core(None).name == "main"
    assert settings.resolve_core("main").host == "10.0.0.5"
    override = settings.resolve_core(None, host="127.0.0.1", port=9000)
    assert override.host == "127.0.0.1"
    assert override.port == 9000


def test_config_rejects_port_out_of_range(tmp_path: Path) -> None:
    settings = Settings(path=tmp_path / "config.toml")
    with pytest.raises(UsageError):
        settings.resolve_core(None, host="h", port=70000)


def test_dumps_is_stable(tmp_path: Path) -> None:
    settings = Settings(
        path=tmp_path / "x.toml",
        cores={"b": CoreConfig(name="b", host="h2", port=1), "a": CoreConfig(name="a", host="h1", port=2)},
    )
    text = dumps(settings)
    assert text.index("[core.a]") < text.index("[core.b]")
