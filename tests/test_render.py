"""Human views: every command has a readable form."""

from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace
from typing import Any, cast

from roonctl.cli import emit
from roonctl.render import (
    fmt_time,
    human_browse,
    human_discover,
    human_now,
    human_outputs,
    human_play,
    human_queue,
    human_status,
    human_volume,
    human_zones,
    json_text,
    now_playing_line,
    safe,
    stream_text,
    table,
    terse_payload,
    truncate,
)

ZONE = {
    "zone_id": "z1",
    "display_name": "Zone One",
    "state": "playing",
    "outputs": [{"output_id": "o1", "volume": {"type": "number", "min": 0, "max": 100, "value": 42}}],
    "now_playing": {
        "seek_position": 42,
        "length": 3661,
        "three_line": {"line1": "Test Title", "line2": "Test Artist", "line3": "Test Album"},
    },
    "settings": {"shuffle": True, "loop": "loop_one"},
}


def test_fmt_time() -> None:
    assert fmt_time(None) == "--:--"
    assert fmt_time(5) == "0:05"
    assert fmt_time(65) == "1:05"
    assert fmt_time(3661) == "1:01:01"
    assert fmt_time(-5) == "0:00"


def test_truncate_uses_ellipsis() -> None:
    assert truncate("short", 10) == "short"
    assert truncate("abcdefgh", 5) == "abcd…"
    assert truncate("abcdef", 0) == "…"


def test_safe_replaces_terminal_control_characters_but_keeps_layout() -> None:
    assert safe("plain") == "plain"
    assert safe("a\tb\nc") == "a\tb\nc"
    assert safe("\x1b[31mred\x07") == "\ufffd[31mred\ufffd"
    assert safe("c1\x9b") == "c1\ufffd"


def test_json_text_escapes_only_when_the_stream_cannot_encode() -> None:
    payload = {"title": "Björk — Jóga", "zone": "日本"}
    assert "Björk" in json_text(payload)
    wrapped = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")
    escaped = json_text(payload, stream=wrapped)
    assert escaped.isascii()
    assert json.loads(escaped) == payload


def test_stream_text_replaces_only_unencodable_characters() -> None:
    assert stream_text("plain") == "plain"
    wrapped = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")
    assert stream_text("Björk 日本 —", wrapped) == "Björk ?? —"


def test_emit_keeps_legacy_windows_codepage_output_as_valid_json(monkeypatch) -> None:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252", newline="")
    monkeypatch.setattr(sys, "stdout", stream)
    emit(cast(Any, SimpleNamespace(json_mode=True, compact=False, terse=False)), {"title": "Björk — 日本"})
    stream.flush()
    text = buffer.getvalue().decode("cp1252")
    assert json.loads(text) == {"title": "Björk — 日本"}
    assert "\\u65e5" in text


def test_truncate_and_table_strip_terminal_control_characters() -> None:
    # Regression for L-3: a Core's display name or a track tag must not be able to
    # retitle the window, clear the screen or set the clipboard through a human view.
    assert "\x1b" not in truncate("\x1b[2Jpwned", 40)
    rendered = table(["A"], [["\x1b]0;title\x07"]])
    assert "\x1b" not in rendered
    assert "\x07" not in rendered


def test_human_discover_strips_control_characters_from_a_core_name() -> None:
    payload = {"cores": [{"display_name": "\x1b[2JFAKE-CORE", "host": "10.0.0.5", "port": 9330}], "duration_ms": 1}
    rendered = human_discover(payload)
    assert "\x1b" not in rendered
    assert "FAKE-CORE" in rendered


def test_table_aligns_columns() -> None:
    rendered = table(["A", "B"], [["x", "long"]])
    assert rendered.splitlines()[0].startswith("A  B")
    assert "x  long" in rendered


def test_now_playing_line_fallbacks() -> None:
    assert now_playing_line(ZONE) == "Test Title — Test Artist"
    two = {"now_playing": {"two_line": {"line1": "Title", "line2": "Artist"}}}
    assert now_playing_line(two) == "Title — Artist"
    one = {"now_playing": {"one_line": {"line1": "Only"}}}
    assert now_playing_line(one) == "Only"
    assert now_playing_line({}) == "—"


def test_human_zones_and_outputs() -> None:
    zones = human_zones([ZONE, {"display_name": "Empty", "state": "stopped", "outputs": []}])
    assert "ZONE" in zones
    assert "Zone One" in zones and "42%" in zones and "Test Title" in zones
    assert "Empty" in zones and "—" in zones
    outputs = human_outputs(
        [
            {
                "output_id": "o1",
                "display_name": "Speaker",
                "zone_id": "z1",
                "state": "playing",
                "volume": {"min": 0, "max": 100, "value": 10},
            },
            {"output_id": "o2", "display_name": "Other", "state": "idle"},
        ]
    )
    assert "Speaker" in outputs and "10%" in outputs
    assert "Other" in outputs and "idle" in outputs


def test_human_now_with_and_without_details() -> None:
    rendered = human_now(ZONE)
    assert "Zone One — playing" in rendered
    assert "Test Title" in rendered
    assert "1:01:01" in rendered
    assert "shuffle on" in rendered
    assert "loop loop_one" in rendered
    minimal = human_now({"display_name": "Zone One", "state": "stopped", "now_playing": {}})
    assert "Zone One — stopped" in minimal


def test_human_browse_with_and_without_title() -> None:
    items = [{"title": "Test Album", "subtitle": "Test Artist", "hint": "action_list"}]
    titled = human_browse(items, "Albums")
    assert "Albums" in titled and "(1 shown)" in titled
    untitled = human_browse(items)
    assert "1 item(s)" in untitled
    assert "action_list" in untitled
    assert human_browse([], "Empty").splitlines()[0] == "Empty"


def test_human_queue() -> None:
    rendered = human_queue(
        [
            {
                "queue_item_id": 11,
                "length": 562,
                "three_line": {"line1": "Test Title", "line2": "Test Artist"},
            },
            {"queue_item_id": 12, "length": 1, "one_line": {"line1": "Single"}},
        ],
        "Zone One",
    )
    assert "Queue for Zone One" in rendered
    assert "Test Title" in rendered and "9:22" in rendered
    assert "Single" in rendered


def test_human_volume() -> None:
    rendered = human_volume(
        [
            {"display_name": "Speaker", "percent": 42, "muted": False, "type": "number"},
            {"display_name": "Amp", "percent": None, "muted": True, "type": None},
        ]
    )
    assert "Speaker" in rendered and "42%" in rendered
    assert "Amp" in rendered and "muted" in rendered


def test_human_play() -> None:
    assert "would run" in human_play({"dry_run": True, "action": "Play Now", "item": "Test Album"})
    assert "ran" in human_play({"dry_run": False, "action": "Play Now", "item": "Test Album"})


def test_human_discover() -> None:
    assert "No Roon Cores" in human_discover([])
    rendered = human_discover([{"display_name": "Core", "host": "10.0.0.5", "port": 9330, "display_version": "2.75"}])
    assert "Core" in rendered and "10.0.0.5" in rendered


def test_human_status_full_and_minimal() -> None:
    rendered = human_status(
        {
            "core": {"display_name": "Core", "display_version": "2.75", "host": "h", "port": 9330},
            "authorized": True,
            "zones": 2,
            "latency_ms": 4,
            "tokens": {"exists": True, "secure": False, "path": "/tmp/tokens.json"},
            "error": "auth_required",
        }
    )
    assert "Core 2.75" in rendered
    assert "authorized: yes" in rendered
    assert "zones:     2" in rendered
    assert "latency:   4 ms" in rendered
    assert "permissions were repaired" in rendered
    assert "error:     auth_required" in rendered
    assert "authorized: no" in human_status({"authorized": False})


def test_json_text_compact_drops_padding_and_keeps_the_document() -> None:
    payload = {"zone_id": "z1", "items": [{"item_key": "k", "title": "A B"}]}
    compact = json_text(payload, indent=None, compact=True)
    assert compact == '{"zone_id":"z1","items":[{"item_key":"k","title":"A B"}]}'
    assert json.loads(compact) == payload
    assert json_text(payload) == json.dumps(payload, ensure_ascii=False)


def test_json_text_terse_drops_only_empty_fields() -> None:
    payload = {
        "zone_id": "z1",
        "item_key": "k",
        "three_line": {"line1": "A", "line2": ""},
        "hint": None,
        "items": [{"item_key": "k2", "subtitle": None, "index": 0, "flag": False}, {}],
        "empty_list": [],
        "empty_object": {"nested": None},
        "zero": 0,
        "false": False,
    }
    assert terse_payload(payload) == {
        "zone_id": "z1",
        "item_key": "k",
        "three_line": {"line1": "A"},
        "items": [{"item_key": "k2", "index": 0, "flag": False}, {}],
        "zero": 0,
        "false": False,
    }
    compact = json_text(payload, compact=True, terse=True)
    assert compact == (
        '{"zone_id":"z1","item_key":"k","three_line":{"line1":"A"},'
        '"items":[{"item_key":"k2","index":0,"flag":false},{}],"zero":0,"false":false}'
    )
    assert json_text(payload) == json.dumps(payload, ensure_ascii=False)  # default unchanged
