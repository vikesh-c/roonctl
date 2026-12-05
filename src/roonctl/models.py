"""Typed views of the JSON objects Roon sends.

Roon's Extension API is JSON-over-MOO. These TypedDicts name the fields this client
relies on; unknown fields are preserved because commands print the raw object the
Core sent. Parsers validate only what we index, so a new Roon field cannot break us.

Every parser is a boundary: it checks the fields we read and returns the named model.
Nothing past this module handles a raw JSON mapping or casts a reply.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Required, TypedDict, TypeVar, cast

from .errors import ProtocolError

T = TypeVar("T")


class Volume(TypedDict, total=False):
    """One output's volume control.

    Nothing is ``Required``: an ``incremental`` control has no absolute value, and
    Roon omits ``step`` on some outputs. Present fields are still type-checked.
    """

    type: str
    min: float
    max: float
    value: float
    step: float
    is_muted: bool


class SourceControl(TypedDict, total=False):
    control_key: str
    display_name: str
    status: str
    supports_standby: bool


class Output(TypedDict, total=False):
    output_id: Required[str]
    zone_id: str
    display_name: Required[str]
    state: str
    volume: Volume
    source_controls: list[SourceControl]
    can_group_with_output_ids: list[str]


class TextLines(TypedDict, total=False):
    line1: str
    line2: str
    line3: str


class NowPlaying(TypedDict, total=False):
    seek_position: int | None
    length: int | None
    image_key: str | None
    one_line: TextLines
    two_line: TextLines
    three_line: TextLines


class ZoneSettings(TypedDict, total=False):
    loop: str
    shuffle: bool
    auto_radio: bool


class Zone(TypedDict, total=False):
    zone_id: Required[str]
    display_name: Required[str]
    outputs: list[Output]
    state: str
    seek_position: int | None
    is_previous_allowed: bool
    is_next_allowed: bool
    is_pause_allowed: bool
    is_play_allowed: bool
    is_seek_allowed: bool
    queue_items_remaining: int
    queue_time_remaining: int
    settings: ZoneSettings
    now_playing: NowPlaying


class SeekUpdate(TypedDict, total=False):
    zone_id: str
    seek_position: int
    queue_time_remaining: int


class InputPrompt(TypedDict, total=False):
    prompt: str
    action: str
    value: str
    is_password: bool


class BrowseList(TypedDict, total=False):
    title: str
    subtitle: str | None
    image_key: str | None
    count: int
    level: int
    display_offset: int
    hint: str | None


class BrowseItem(TypedDict, total=False):
    title: Required[str]
    subtitle: str | None
    image_key: str | None
    item_key: str
    hint: str | None
    input_prompt: InputPrompt


class QueueItem(TypedDict, total=False):
    queue_item_id: Required[int]
    length: int | None
    image_key: str | None
    one_line: TextLines
    two_line: TextLines
    three_line: TextLines


class CoreInfo(TypedDict, total=False):
    core_id: Required[str]
    display_name: str
    display_version: str
    email: str
    token: str
    provides_services: list[dict[str, object]]


class CoreStatus(TypedDict):
    """The Core session a command reports: connection facts, never the token."""

    core_id: str
    display_name: str
    display_version: str
    host: str
    port: int
    url: str
    authorized: bool
    extension_id: str
    extension_name: str


class ExtensionBody(TypedDict, total=False):
    """The registry:1/register body; the token is present only when one is held."""

    extension_id: str
    display_name: str
    display_version: str
    publisher: str
    email: str
    website: str
    required_services: list[str]
    optional_services: list[str]
    provided_services: list[str]
    token: str


class BrowseResponse(TypedDict, total=False):
    """A browse:1/browse reply after the action default has been filled in."""

    action: Required[str]
    list: BrowseList
    items: list[BrowseItem]
    item: BrowseItem
    offset: int
    message: str
    is_error: bool


class WatchEvent(TypedDict, total=False):
    """One NDJSON record from ``roonctl watch``.

    ``event`` is the only key every record has; the rest belong to the event kind.
    ``ts`` is added by the stream just before the record is emitted.
    """

    event: Required[str]
    change: str
    zone: Zone
    zone_id: str | None
    seek_position: int | None
    queue_time_remaining: int | None
    output: Output
    output_id: str | None
    items: list[QueueItem]
    changes: list[QueueItem]
    zones: list[Zone]
    queue_items: list[QueueItem]
    outputs: list[Output]
    events: int
    reason: str
    ts: str


class ZoneRef(TypedDict):
    """How a resolved zone is named in output and error candidates."""

    zone_id: str | None
    display_name: str


class OutputRef(TypedDict):
    output_id: str | None
    display_name: str
    zone_id: str | None


def _typed(mapping: Mapping[str, object], _model: type[T]) -> T:
    """Return a validated mapping as its named model.

    The single cast in the client: every caller has already validated the fields it
    indexes, and unknown Core fields are preserved the way JSON output expects.
    """
    return cast(T, dict(mapping))


def as_mapping(value: object, what: str) -> Mapping[str, object]:
    """A JSON object, or a protocol error naming what was expected."""
    if not isinstance(value, Mapping):
        raise ProtocolError(f"expected a JSON object for {what}, got {type(value).__name__}")
    return cast(Mapping[str, object], value)


def require_str(mapping: Mapping[str, object], key: str, what: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise ProtocolError(f"{what} is missing the string field {key!r}")
    return value


def require_int(mapping: Mapping[str, object], key: str, what: str) -> int:
    value = mapping.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ProtocolError(f"{what} is missing the integer field {key!r}")
    return value


def _check_number(mapping: Mapping[str, object], key: str, what: str) -> None:
    value = mapping.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise ProtocolError(f"{what} has a non-numeric {key!r}: {type(value).__name__}")


def _check_string(mapping: Mapping[str, object], key: str, what: str) -> None:
    value = mapping.get(key)
    if value is not None and not isinstance(value, str):
        raise ProtocolError(f"{what} has a non-string {key!r}: {type(value).__name__}")


def _check_bool(mapping: Mapping[str, object], key: str, what: str) -> None:
    value = mapping.get(key)
    if value is not None and not isinstance(value, bool):
        raise ProtocolError(f"{what} has a non-boolean {key!r}: {type(value).__name__}")


def optional_int(mapping: Mapping[str, object], key: str) -> int | None:
    value = mapping.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_volume(raw: object, what: str = "volume") -> Volume:
    mapping = as_mapping(raw, what)
    _check_string(mapping, "type", what)
    for key in ("min", "max", "value", "step"):
        _check_number(mapping, key, what)
    _check_bool(mapping, "is_muted", what)
    return _typed(mapping, Volume)


def with_volume_value(volume: Volume, value: float) -> Volume:
    """A copy of a volume object with a different ``value``, still a Volume."""
    payload = dict(volume)
    payload["value"] = value
    return _typed(payload, Volume)


def parse_output(raw: object, what: str = "output") -> Output:
    mapping = as_mapping(raw, what)
    require_str(mapping, "output_id", what)
    require_str(mapping, "display_name", what)
    volume = mapping.get("volume")
    if volume is not None:
        copied = dict(mapping)
        copied["volume"] = parse_volume(volume, f"{what} volume")
        mapping = copied
    return _typed(mapping, Output)


def parse_zone(raw: object) -> Zone:
    mapping = as_mapping(raw, "zone")
    require_str(mapping, "zone_id", "zone")
    require_str(mapping, "display_name", "zone")
    outputs = mapping.get("outputs")
    if outputs is not None and not isinstance(outputs, list):
        raise ProtocolError(f"zone has a non-list 'outputs': {type(outputs).__name__}")
    if isinstance(outputs, list):
        copied = dict(mapping)
        copied["outputs"] = [parse_output(item, "zone output") for item in outputs]
        mapping = copied
    return _typed(mapping, Zone)


def parse_zones(body: object) -> list[Zone]:
    mapping = as_mapping(body, "get_zones response")
    raw_zones = mapping.get("zones")
    if not isinstance(raw_zones, list):
        raise ProtocolError("get_zones response is missing the 'zones' list")
    return [parse_zone(item) for item in raw_zones]


def parse_outputs(body: object) -> list[Output]:
    mapping = as_mapping(body, "get_outputs response")
    raw_outputs = mapping.get("outputs")
    if not isinstance(raw_outputs, list):
        raise ProtocolError("get_outputs response is missing the 'outputs' list")
    return [parse_output(item) for item in raw_outputs]


def parse_output_list(value: object, what: str = "outputs list") -> list[Output]:
    if not isinstance(value, list):
        raise ProtocolError(f"{what} is not a list")
    return [parse_output(item, what) for item in value]


def parse_queue_list(value: object, what: str = "queue list") -> list[QueueItem]:
    if not isinstance(value, list):
        raise ProtocolError(f"{what} is not a list")
    return [parse_queue_item(item, "queue item") for item in value]


def parse_queue_item(raw: object, what: str = "queue item") -> QueueItem:
    mapping = as_mapping(raw, what)
    require_int(mapping, "queue_item_id", what)
    return _typed(mapping, QueueItem)


def parse_queue_items(body: object) -> list[QueueItem]:
    mapping = as_mapping(body, "queue response")
    raw_items = mapping.get("items")
    if not isinstance(raw_items, list):
        raise ProtocolError("queue response is missing the 'items' list")
    return parse_queue_list(raw_items, "queue item")


def parse_seek_update(raw: object) -> SeekUpdate:
    return _typed(as_mapping(raw, "seek update"), SeekUpdate)


def parse_list(body: object) -> BrowseList:
    mapping = as_mapping(body, "browse response")
    raw_list = mapping.get("list")
    return _typed(as_mapping(raw_list, "browse list"), BrowseList) if raw_list is not None else BrowseList()


def parse_item(raw: object) -> BrowseItem:
    mapping = as_mapping(raw, "browse item")
    require_str(mapping, "title", "browse item")
    return _typed(mapping, BrowseItem)


def parse_items(body: object) -> tuple[list[BrowseItem], BrowseList, int]:
    mapping = as_mapping(body, "browse load response")
    raw_items = mapping.get("items")
    if not isinstance(raw_items, list):
        raise ProtocolError("browse load response is missing the 'items' list")
    items = [parse_item(item) for item in raw_items]
    listing = parse_list(mapping)
    offset = optional_int(mapping, "offset") or 0
    return items, listing, offset


def parse_browse_response(raw: object) -> BrowseResponse:
    """A browse reply with its action filled in: an absent action means list or none."""
    result = dict(as_mapping(raw, "browse response"))
    action = result.get("action")
    if action is None:
        action = "list" if "list" in result else "none"
    result["action"] = action
    return _typed(result, BrowseResponse)


def parse_core_info(raw: object, what: str = "registry info") -> CoreInfo:
    mapping = as_mapping(raw, what)
    require_str(mapping, "core_id", what)
    for key in ("display_name", "display_version", "email", "token"):
        _check_string(mapping, key, what)
    services = mapping.get("provides_services")
    if services is not None and (
        not isinstance(services, list) or any(not isinstance(entry, Mapping) for entry in services)
    ):
        raise ProtocolError(f"{what} has a malformed 'provides_services' list")
    return _typed(mapping, CoreInfo)


def display_name_of(zone: Zone) -> str:
    return zone.get("display_name") or zone.get("zone_id") or "unknown zone"
