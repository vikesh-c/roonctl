"""Read-only commands against the fake Core."""

from __future__ import annotations

import json

from .fake_core import FakeRoonCore
from .helpers import json_out, run_cli


def test_zones_lists_state_volume_and_now_playing(paired: dict[str, str]) -> None:
    code, data, err = json_out(["zones"], paired)
    assert code == 0, err
    assert [zone["display_name"] for zone in data] == ["Zone One", "Office"]
    living = data[0]
    assert living["state"] == "playing"
    assert living["outputs"][0]["volume_percent"] == 42
    assert living["now_playing"]["three_line"]["line1"] == "Test Title"


def test_zones_filter_by_output_name(paired: dict[str, str]) -> None:
    code, data, err = json_out(["zones", "--zone", "Office"], paired)
    assert code == 0, err
    assert [zone["display_name"] for zone in data] == ["Office"]


def test_outputs_include_volume_percent(paired: dict[str, str]) -> None:
    code, data, err = json_out(["outputs"], paired)
    assert code == 0, err
    assert {output["output_id"] for output in data} == {"out-living", "out-office"}
    assert {output["volume_percent"] for output in data} == {42, 20}


def test_now_reports_track_and_settings(paired: dict[str, str]) -> None:
    code, data, err = json_out(["now", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["zone_id"] == "zone-living"
    assert data["now_playing"]["three_line"]["line2"] == "Test Artist"
    assert data["settings"]["shuffle"] is False
    assert data["outputs"][0]["volume_percent"] == 42


def test_queue_is_read_only_and_paged(paired: dict[str, str]) -> None:
    code, data, err = json_out(["queue", "--zone", "Zone One", "--limit", "1"], paired)
    assert code == 0, err
    assert len(data["items"]) == 1
    assert data["items"][0]["queue_item_id"] == 11


def test_browse_root_lists_hierarchies(paired: dict[str, str]) -> None:
    code, data, err = json_out(["browse"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Library", "Internet Radio"]
    assert data["items"][0]["item_key"] == "library"


def test_browse_descends_a_path(paired: dict[str, str]) -> None:
    code, data, err = json_out(["browse", "Library", "Albums"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Test Album", "Live at the Sands"]
    assert data["items"][0]["hint"] == "action_list"


def test_library_hierarchy_command(paired: dict[str, str]) -> None:
    code, data, err = json_out(["albums", "--limit", "1"], paired)
    assert code == 0, err
    assert data["items"][0]["title"] == "Test Album"
    assert data["count"] == 2


def test_library_command_match_filters(paired: dict[str, str]) -> None:
    code, data, err = json_out(["albums", "--match", "sands"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Live at the Sands"]


def test_search_returns_mixed_items(paired: dict[str, str]) -> None:
    code, data, err = json_out(["search", "test"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Test Album", "Artists", "Albums", "Tracks"]
    assert all(item["hint"] == "list" for item in data["items"])
    assert data["query"] == "test"


def test_internet_radio_uses_radio_hierarchy(paired: dict[str, str]) -> None:
    code, data, err = json_out(["internet-radio"], paired)
    assert code == 0, err
    assert data["hierarchy"] == "internet_radio"
    assert [item["title"] for item in data["items"]] == ["Jazz FM"]
    assert data["items"][0]["hint"] == "action"


def test_tracks_walks_the_library_because_roon_has_no_tracks_hierarchy(paired: dict[str, str]) -> None:
    code, data, err = json_out(["tracks", "--limit", "1"], paired)
    assert code == 0, err
    assert data["hierarchy"] == "browse"
    assert data["path"] == ["Library", "Tracks"]
    assert [item["title"] for item in data["items"]] == ["Test Title"]


def test_browse_offset_starts_at_the_offset(paired: dict[str, str]) -> None:
    code, data, err = json_out(["browse", "Library", "Long Tracks", "--offset", "120", "--limit", "3"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Track 0120", "Track 0121", "Track 0122"]
    assert data["offset"] == 120


def test_browse_all_with_offset_reads_to_the_end(paired: dict[str, str]) -> None:
    code, data, err = json_out(["browse", "Library", "Long Tracks", "--all", "--offset", "2103"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Track 2103", "We No Speak\xa0Americano"]


def test_browse_match_scans_past_the_display_limit(paired: dict[str, str]) -> None:
    code, data, err = json_out(["browse", "Library", "Long Tracks", "--match", "Track 2050"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Track 2050"]


def test_browse_match_folds_typographic_characters(paired: dict[str, str]) -> None:
    """The last title holds a non-breaking space; a typed space must still match."""
    code, data, err = json_out(["browse", "Library", "Long Tracks", "--match", "We No Speak Americano"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["We No Speak\xa0Americano"]


def test_library_offset_starts_at_the_offset(paired: dict[str, str]) -> None:
    code, data, err = json_out(["albums", "--offset", "1", "--limit", "1"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Live at the Sands"]
    assert data["offset"] == 1


def test_unknown_browse_hierarchy_is_refused_like_the_core(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["browse", "--hierarchy", "tracks"], paired)
    assert code == 9
    payload = __import__("json").loads(err)
    assert payload["error"]["code"] == "core_refused"
    assert "InvalidHierarchy" in payload["error"]["message"]


def test_browse_refuses_to_select_an_action(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["browse", "Library", "Albums", "Test Album", "Play Now"], paired)
    assert code == 2
    payload = __import__("json").loads(err)
    assert payload["error"]["code"] == "action_item"


def test_browse_item_key_requires_a_hint(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The hint is what tells the command the item is safe to select."""
    code, _out, err = run_cli(["browse", "--item-key", "radio-jazz-fm"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "item_hint_required"
    assert core.executed == []


def test_browse_item_hint_requires_an_item_key(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = run_cli(["browse", "--item-hint", "list"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "item_hint_without_key"
    assert core.executed == []


def test_browse_item_key_refuses_an_action(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = run_cli(["browse", "--item-key", "radio-jazz-fm", "--item-hint", "action"], paired)
    assert code == 2
    payload = json.loads(err)
    assert payload["error"]["code"] == "action_item"
    assert "play" in payload["error"]["hint"]
    assert core.executed == []


def test_browse_item_key_with_a_list_hint_descends(paired: dict[str, str]) -> None:
    code, data, err = json_out(["browse", "--item-key", "library", "--item-hint", "list"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]][:1] == ["Albums"]


def test_browse_dry_run_item_key_sends_no_selection(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        [
            "--dry-run",
            "browse",
            "--hierarchy",
            "settings",
            "--item-key",
            "settings-search",
            "--item-hint",
            "list",
            "--input",
            "test",
        ],
        paired,
    )
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["executed"] is False
    assert data["item_key"] == "settings-search"
    assert data["items"] == []
    assert core.executed == []
    assert [name for name, _body in core.calls if name in {"browse_input", "select_action"}] == []


def test_human_output_is_a_table(paired: dict[str, str]) -> None:
    code, out, err = run_cli(["--human", "zones"], paired)
    assert code == 0, err
    assert out.splitlines()[0].startswith("ZONE")
    assert "Zone One" in out


def test_browse_reports_the_list_block(paired: dict[str, str]) -> None:
    code, data, err = json_out(["browse", "Library", "--all"], paired)
    assert code == 0, err
    assert data["list"]["title"] == "Library"
    assert len(data["items"]) == 9
    assert data["list"]["level"] == 1
    assert data["input"] is None


def test_browse_sends_input_to_an_input_prompt_item(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["browse", "--hierarchy", "settings", "Search", "--input", "test"], paired)
    assert code == 0, err
    assert data["input"] == "test"
    assert [item["title"] for item in data["items"]] == ["Result: test"]
    calls = [body for name, body in core.calls if name == "browse_input"]
    assert calls == [{"item_key": "settings-search", "input": "test"}]


def test_browse_rejects_a_path_and_an_item_key(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["browse", "Library", "--item-key", "library"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "ambiguous_target"


def test_library_command_matches_a_nested_field(paired: dict[str, str]) -> None:
    code, data, err = json_out(["albums", "--match-subtitle", "test"], paired)
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == ["Test Album"]
    assert data["filters"]["match"][0]["field"] == "subtitle"


def test_browse_filters_and_reports_the_paths(paired: dict[str, str]) -> None:
    code, data, err = json_out(
        ["browse", "Library", "Long Tracks", "--match-title", "Track 205", "--exclude-title", "Track 2050"], paired
    )
    assert code == 0, err
    assert [item["title"] for item in data["items"]] == [f"Track {index}" for index in range(2051, 2060)]
    assert data["filters"]["exclude"][0]["text"] == "Track 2050"


def test_browse_warns_when_an_exclude_matches_nothing(paired: dict[str, str]) -> None:
    code, data, err = json_out(
        ["browse", "Library", "Long Tracks", "--match-title", "Track 205", "--exclude-title", "No Such"], paired
    )
    assert code == 0, err
    assert data["warnings"] == ["--exclude-title 'No Such' matched no item"]


def test_tracks_warns_when_an_exclude_matches_nothing(paired: dict[str, str]) -> None:
    code, data, err = json_out(["tracks", "--match-title", "Test Title", "--exclude-title", "No Such"], paired)
    assert code == 0, err
    assert data["warnings"] == ["--exclude-title 'No Such' matched no item"]


def test_browse_no_filter_match_names_the_fields_it_saw(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["browse", "Library", "Long Tracks", "--match", "nobody"], paired)
    assert code == 5
    error = json.loads(err)["error"]
    assert error["code"] == "no_items_matched"
    assert "subtitle" in error["details"]["available_fields"]


def test_compact_json_is_one_line_and_keeps_every_key(paired: dict[str, str]) -> None:
    code, pretty, err = run_cli(["zones", "--json"], paired)
    compact_code, compact, compact_err = run_cli(["zones", "--json", "--compact"], paired)
    assert code == compact_code == 0, err + compact_err
    assert compact.count("\n") == 1 and compact.endswith("\n")
    assert len(compact) < len(pretty)
    assert json.loads(compact) == json.loads(pretty)


def test_compact_hoists_from_after_the_subcommand(paired: dict[str, str]) -> None:
    code, out, err = run_cli(["zones", "--compact"], paired)
    assert code == 0, err
    assert out.count("\n") == 1
    assert '": ' not in out
    assert json.loads(out)[0]["zone_id"] == "zone-living"


def test_compact_error_is_one_line_with_its_code(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["--compact", "now", "--zone", "no-such-zone"], paired)
    assert code == 5
    assert err.count("\n") == 1
    assert '": ' not in err
    assert json.loads(err)["error"]["code"] == "zone_not_found"


def _without_empty(value: object) -> object:
    if isinstance(value, dict):
        kept = {}
        for key, item in value.items():
            reduced = _without_empty(item)
            if reduced is None or (isinstance(reduced, (str, list, dict)) and len(reduced) == 0):
                continue
            kept[key] = reduced
        return kept
    if isinstance(value, list):
        return [_without_empty(item) for item in value]
    return value


def test_terse_json_drops_empty_fields_and_keeps_actionable_ones(paired: dict[str, str]) -> None:
    code, pretty_out, err = run_cli(["zones", "--json"], paired)
    assert code == 0, err
    terse_code, terse_out, terse_err = run_cli(["zones", "--json", "--terse", "--compact"], paired)
    assert terse_code == 0, terse_err
    pretty = json.loads(pretty_out)
    terse = json.loads(terse_out)
    assert terse == _without_empty(pretty)
    assert len(terse_out) < len(pretty_out)
    assert terse[0]["zone_id"]
    playing = next(zone for zone in terse if zone.get("now_playing"))
    assert playing["now_playing"]["three_line"]["line1"]

    code, items_out, err = run_cli(["browse", "--json"], paired)
    assert code == 0, err
    terse_code, terse_items_out, terse_err = run_cli(["browse", "--json", "--terse", "--compact"], paired)
    assert terse_code == 0, terse_err
    assert json.loads(terse_items_out) == _without_empty(json.loads(items_out))
    assert len(terse_items_out) < len(items_out)
    first = json.loads(terse_items_out)["items"][0]
    assert first["item_key"] and first["hint"]


def test_terse_error_keeps_code_and_hint(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["--terse", "--compact", "now", "--zone", "no-such-zone"], paired)
    assert code == 5
    assert '": ' not in err
    payload = json.loads(err)["error"]
    assert payload["code"] == "zone_not_found"
    assert payload["hint"]
