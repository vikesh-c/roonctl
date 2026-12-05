"""Every failure branch of the typed boundary, with the message a caller sees.

``models.py`` is the one place a Core payload is trusted. A malformed reply must not
reach a command body as a missing key or a ``KeyError``; each parser raises
:class:`ProtocolError` (exit 10) naming the field it wanted. These cases pin both the
exception and its message, so the contract is proved on bad input as well as good.
"""

from __future__ import annotations

import json
from functools import partial

import pytest

from roonctl.errors import ExitCode, ProtocolError
from roonctl.models import (
    parse_browse_response,
    parse_core_info,
    parse_item,
    parse_items,
    parse_list,
    parse_output,
    parse_output_list,
    parse_outputs,
    parse_queue_items,
    parse_queue_list,
    parse_seek_update,
    parse_volume,
    parse_zone,
    parse_zones,
)

from .fake_core import FakeRoonCore
from .helpers import json_out

ZONE = {"zone_id": "z1", "display_name": "One"}
OUTPUT = {"output_id": "o1", "display_name": "Amp"}


def _raises(parser, raw, message: str) -> None:
    with pytest.raises(ProtocolError) as caught:
        parser(raw)
    assert caught.value.message == message
    assert caught.value.code == "protocol_error"
    assert caught.value.exit_code == ExitCode.PROTOCOL


@pytest.mark.parametrize(
    ("parser", "raw", "what"),
    [
        (parse_zone, "nope", "zone"),
        (parse_output, 5, "output"),
        (parse_volume, [], "volume"),
        (parse_seek_update, None, "seek update"),
        (parse_item, 3, "browse item"),
        (parse_zones, [], "get_zones response"),
        (parse_outputs, "nope", "get_outputs response"),
        (parse_queue_items, 1, "queue response"),
        (parse_items, False, "browse load response"),
        (parse_browse_response, "list", "browse response"),
        (parse_core_info, [], "registry info"),
    ],
)
def test_a_non_object_reply_names_the_expectation(parser, raw, what) -> None:
    _raises(parser, raw, f"expected a JSON object for {what}, got {type(raw).__name__}")


def test_a_zone_must_name_itself_and_its_people_see() -> None:
    _raises(parse_zone, {"display_name": "One"}, "zone is missing the string field 'zone_id'")
    _raises(parse_zone, {"zone_id": "z1"}, "zone is missing the string field 'display_name'")
    _raises(parse_zone, {"zone_id": "", "display_name": "One"}, "zone is missing the string field 'zone_id'")
    _raises(parse_zone, {"zone_id": 1, "display_name": "One"}, "zone is missing the string field 'zone_id'")


def test_a_zone_output_is_validated_like_a_zone() -> None:
    _raises(
        parse_zone,
        {**ZONE, "outputs": [{"display_name": "Amp"}]},
        "zone output is missing the string field 'output_id'",
    )
    _raises(
        parse_zone, {**ZONE, "outputs": [{"output_id": "o1"}]}, "zone output is missing the string field 'display_name'"
    )
    _raises(parse_zone, {**ZONE, "outputs": ["amp"]}, "expected a JSON object for zone output, got str")


def test_a_zone_outputs_container_must_be_a_list_or_null() -> None:
    for bad in ("nope", 5, {"output_id": "o1"}):
        _raises(parse_zone, {**ZONE, "outputs": bad}, f"zone has a non-list 'outputs': {type(bad).__name__}")
    assert parse_zone({**ZONE, "outputs": None}).get("outputs") is None


def test_an_output_requires_an_id_and_a_name() -> None:
    _raises(parse_output, {"display_name": "Amp"}, "output is missing the string field 'output_id'")
    _raises(parse_output, {"output_id": "o1"}, "output is missing the string field 'display_name'")


def test_a_volume_field_of_the_wrong_type_is_a_protocol_error() -> None:
    _raises(parse_volume, {"type": 1}, "volume has a non-string 'type': int")
    for key in ("min", "max", "value", "step"):
        _raises(parse_volume, {key: "loud"}, f"volume has a non-numeric {key!r}: str")
        _raises(parse_volume, {key: True}, f"volume has a non-numeric {key!r}: bool")
    _raises(parse_volume, {"is_muted": "yes"}, "volume has a non-boolean 'is_muted': str")


def test_a_volume_reaches_its_message_through_an_output() -> None:
    _raises(parse_output, {**OUTPUT, "volume": []}, "expected a JSON object for output volume, got list")
    _raises(parse_output, {**OUTPUT, "volume": {"value": "loud"}}, "output volume has a non-numeric 'value': str")


def test_a_zone_list_must_be_a_list() -> None:
    for body in ({}, {"zones": None}, {"zones": "one"}):
        _raises(parse_zones, body, "get_zones response is missing the 'zones' list")


def test_an_output_list_must_be_a_list() -> None:
    for body in ({}, {"outputs": None}, {"outputs": 1}):
        _raises(parse_outputs, body, "get_outputs response is missing the 'outputs' list")


def test_parse_output_list_rejects_a_scalar_and_validates_each_entry() -> None:
    _raises(parse_output_list, "o1", "outputs list is not a list")
    _raises(partial(parse_output_list, what="watch outputs"), "o1", "watch outputs is not a list")
    with pytest.raises(ProtocolError) as caught:
        parse_output_list([OUTPUT, {"output_id": "o2"}])
    assert caught.value.message == "outputs list is missing the string field 'display_name'"


def test_parse_queue_list_rejects_a_scalar_and_validates_each_item() -> None:
    _raises(parse_queue_list, "items", "queue list is not a list")
    _raises(partial(parse_queue_list, what="queue changes"), "items", "queue changes is not a list")
    _raises(parse_queue_list, ["track"], "expected a JSON object for queue item, got str")


def test_a_queue_item_must_carry_its_id() -> None:
    _raises(parse_queue_list, [{"three_line": {}}], "queue item is missing the integer field 'queue_item_id'")
    _raises(parse_queue_list, [{"queue_item_id": "1"}], "queue item is missing the integer field 'queue_item_id'")
    _raises(parse_queue_list, [{"queue_item_id": True}], "queue item is missing the integer field 'queue_item_id'")


def test_a_queue_response_must_carry_its_items_list() -> None:
    for body in ({}, {"items": None}, {"items": {}}):
        _raises(parse_queue_items, body, "queue response is missing the 'items' list")


def test_a_browse_item_needs_a_title() -> None:
    _raises(parse_item, {"item_key": "k"}, "browse item is missing the string field 'title'")
    _raises(parse_item, {"title": ""}, "browse item is missing the string field 'title'")


def test_a_browse_load_response_must_carry_its_items_list() -> None:
    for body in ({}, {"items": 1}, {"items": "row"}):
        _raises(parse_items, body, "browse load response is missing the 'items' list")


def test_a_browse_list_must_be_an_object_when_present() -> None:
    _raises(parse_list, {"list": "Library"}, "expected a JSON object for browse list, got str")


def test_an_absent_browse_action_defaults_to_list_or_none() -> None:
    assert parse_browse_response({"list": {"title": "Library"}})["action"] == "list"
    assert parse_browse_response({"items": []})["action"] == "none"
    assert parse_browse_response({"action": "message"})["action"] == "message"


def test_core_info_validates_the_fields_the_client_reads() -> None:
    _raises(parse_core_info, {"display_name": "Core"}, "registry info is missing the string field 'core_id'")
    _raises(parse_core_info, {"core_id": 1}, "registry info is missing the string field 'core_id'")
    _raises(parse_core_info, {"core_id": "c", "display_name": 2}, "registry info has a non-string 'display_name': int")
    _raises(
        parse_core_info,
        {"core_id": "c", "provides_services": {}},
        "registry info has a malformed 'provides_services' list",
    )
    _raises(
        parse_core_info,
        {"core_id": "c", "provides_services": ["transport"]},
        "registry info has a malformed 'provides_services' list",
    )


def test_a_well_formed_reply_still_parses() -> None:
    """The strictness must not reject the shapes a real Core sends."""
    zone = parse_zone(
        {
            **ZONE,
            "outputs": [{**OUTPUT, "volume": {"type": "incremental", "is_muted": False}}],
        }
    )
    assert zone["outputs"][0]["volume"] == {"type": "incremental", "is_muted": False}
    info = parse_core_info({"core_id": "c", "provides_services": [{"name": "com.roonlabs.transport:2"}]})
    assert info["core_id"] == "c"
    assert parse_queue_list([{"queue_item_id": 0}])[0]["queue_item_id"] == 0


# -- the wire: a malformed payload becomes exit 10, not a traceback ----------


def _malformed_zones(core: FakeRoonCore) -> None:
    core.zones[0].pop("display_name")


def test_a_zone_without_a_name_exits_10_on_the_wire(paired: dict[str, str], core: FakeRoonCore) -> None:
    _malformed_zones(core)
    code, _out, err = json_out(["zones"], paired)
    assert code == 10, err
    error = json.loads(err)["error"]
    assert error["code"] == "protocol_error"
    assert error["message"] == "zone is missing the string field 'display_name'"
    assert error["exit_code"] == 10


def test_a_zone_output_without_a_name_exits_10_on_the_wire(paired: dict[str, str], core: FakeRoonCore) -> None:
    core.zones[0]["outputs"][0].pop("display_name")
    code, _out, err = json_out(["zones"], paired)
    assert code == 10, err
    assert json.loads(err)["error"]["message"] == "zone output is missing the string field 'display_name'"


def test_a_volume_with_a_string_value_exits_10_on_the_wire(paired: dict[str, str], core: FakeRoonCore) -> None:
    core.zones[0]["outputs"][0]["volume"]["value"] = "loud"
    code, _out, err = json_out(["outputs"], paired)
    assert code == 10, err
    error = json.loads(err)["error"]
    assert error["message"] == "output volume has a non-numeric 'value': str"
    assert error["code"] == "protocol_error"


def test_a_zone_with_a_scalar_outputs_container_exits_10_on_the_wire(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    core.zones[0]["outputs"] = "nope"
    code, _out, err = json_out(["zones"], paired)
    assert code == 10, err
    error = json.loads(err)["error"]
    assert error["code"] == "protocol_error"
    assert error["message"] == "zone has a non-list 'outputs': str"
    assert error["exit_code"] == 10
