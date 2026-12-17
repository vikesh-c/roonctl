"""State-changing commands: plan, execute, verify, and never double-send."""

from __future__ import annotations

import json

from .fake_core import FakeRoonCore, foreign_search_roots, node, play_actions, search_category
from .helpers import json_out, run_cli


def _calls(core: FakeRoonCore, method: str) -> list[dict]:
    return [body for name, body in core.calls if name == method]


CHRISTMAS = "test title"


def _christmas_roots() -> list[dict]:
    """The right list for the live defect query: the track, plus its Tracks group."""
    title = "Test Title (Remastered 1995)"
    return [
        node(
            "right-hit",
            title,
            "action_list",
            subtitle="Test Artist",
            children=[
                node("right-hit-self", title, "action_list", subtitle="Test Artist", children=play_actions("act-right"))
            ],
        ),
        search_category(
            "Tracks",
            10,
            [
                node(
                    "right-track",
                    title,
                    "action_list",
                    subtitle="Test Artist",
                    children=play_actions("act-right-track"),
                )
            ],
        ),
    ]


def test_play_dry_run_executes_nothing(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "play", "--zone", "Zone One", "Library", "Albums", "Test Album"], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["executed"] is False
    assert data["action"] == "Play Now"
    assert core.executed == []


def test_play_executes_play_now(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play", "--zone", "Zone One", "Library", "Albums", "Test Album"], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert core.executed == ["Play Now"]


def test_play_leaf_action_dry_run_does_not_select_it(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "play", "--zone", "Zone One", "Internet Radio", "Jazz FM"], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["executed"] is False
    assert core.executed == []


def test_play_leaf_action_selects_it(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play", "--zone", "Zone One", "Internet Radio", "Jazz FM"], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert core.executed == ["Jazz FM"]


def test_play_item_key_dry_run_needs_a_hint(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["--dry-run", "play", "--zone", "Zone One", "--item-key", "album-kob"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "item_hint_required"


def test_play_item_key_with_hint(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["play", "--zone", "Zone One", "--item-key", "album-kob", "--item-hint", "action_list"], paired
    )
    assert code == 0, err
    assert data["action"] == "Play Now"
    assert core.executed == ["Play Now"]


def test_play_named_action(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["play", "--zone", "Zone One", "Library", "Albums", "Test Album", "--action", "Queue"], paired
    )
    assert code == 0, err
    assert data["action"] == "Queue"
    assert core.executed == ["Queue"]


def test_play_radio(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-radio", "--zone", "Zone One", "Library", "Albums", "Test Album"], paired)
    assert code == 0, err
    assert data["action"] == "Start Radio"
    assert core.executed == ["Start Radio"]


def test_action_runs_named_action(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["action", "--zone", "Zone One", "--item-key", "album-kob", "--action", "Add Next"], paired
    )
    assert code == 0, err
    assert data["action"] == "Add Next"
    assert core.executed == ["Add Next"]


def test_action_accepts_a_browse_path(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["action", "--zone", "Zone One", "Library", "Albums", "Test Album", "--action", "Queue"], paired
    )
    assert code == 0, err
    assert data["action"] == "Queue"
    assert core.executed == ["Queue"]


def test_action_expands_a_play_album_menu(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The album level hides Queue inside its Play Album action_list, as live does."""
    code, data, err = json_out(
        ["action", "--zone", "Zone One", "Library", "Menu Albums", "Test Album Menu", "--action", "Queue"], paired
    )
    assert code == 0, err
    assert data["action"] == "Queue"
    assert core.executed == ["Queue"]


def test_play_named_action_expands_a_play_album_menu(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["play", "--zone", "Zone One", "Library", "Menu Albums", "Test Album Menu", "--action", "Queue"], paired
    )
    assert code == 0, err
    assert data["action"] == "Queue"
    assert core.executed == ["Queue"]


def test_play_radio_expands_a_play_album_menu(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["play-radio", "--zone", "Zone One", "Library", "Menu Albums", "Test Album Menu"], paired
    )
    assert code == 0, err
    assert data["action"] == "Start Radio"
    assert core.executed == ["Start Radio"]


def test_play_resolves_a_title_past_the_first_page(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The list holds 2,105 tracks; a title at 2,050 is past the default load window."""
    code, data, err = json_out(
        ["--dry-run", "play", "--zone", "Zone One", "Library", "Long Tracks", "Track 2050"], paired
    )
    assert code == 0, err
    assert data["item_key"] == "long-2050"
    assert data["action"] == "Play Now"
    assert core.executed == []


def test_path_and_item_key_together_are_refused(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = run_cli(
        ["play", "--zone", "Zone One", "Library", "Albums", "Test Album", "--item-key", "album-kob"], paired
    )
    assert code == 2
    assert json.loads(err)["error"]["code"] == "ambiguous_target"
    assert core.executed == []


def test_play_search_plays_top_result(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play", "--zone", "Zone One", "--search", "test title"], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert data["action"] == "Play Now"
    assert _calls(core, "search") == [{"query": "test title"}]
    assert core.executed == ["Play Now"]


def test_play_search_rejects_a_browse_path(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["play", "--zone", "Zone One", "--search", "test title", "Library"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "usage"


def test_action_search_uses_the_same_connection(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["action", "--zone", "Zone One", "--search", "test title", "--action", "Add Next"], paired
    )
    assert code == 0, err
    assert data["action"] == "Add Next"
    assert _calls(core, "search") == [{"query": "test title"}]
    assert core.executed == ["Add Next"]


def test_action_search_expands_a_self_action_list(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["action", "--zone", "Zone One", "--search", "let go for tonight", "--action", "Add Next"], paired
    )
    assert code == 0, err
    assert data["action"] == "Add Next"
    assert "Play Now" in data["available_actions"]
    assert core.executed == ["Add Next"]


def test_play_radio_search(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-radio", "--zone", "Zone One", "--search", "test title"], paired)
    assert code == 0, err
    assert data["action"] == "Start Radio"
    assert core.executed == ["Start Radio"]


def test_play_search_album_drills_through_the_hit_lists(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The live shape: the hit is a list, its album is a list, Play Album holds the actions."""
    code, data, err = json_out(["play", "--zone", "Zone One", "--search", "test album"], paired)
    assert code == 0, err
    assert data["action"] == "Play Now"
    assert data["item"] == "Test Album"
    assert data["search_path"] == ["Test Album", "Test Album"]
    assert _calls(core, "search") == [{"query": "test album"}]
    assert core.executed == ["Play Now"]


def test_play_search_dry_run_walks_but_selects_nothing(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "play", "--zone", "Zone One", "--search", "test album"], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["executed"] is False
    assert data["action"] == "Play Now"
    assert core.executed == []


def test_play_radio_search_finds_radio_inside_play_artist(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-radio", "--zone", "Zone One", "--search", "foxes"], paired)
    assert code == 0, err
    assert data["action"] == "Start Radio"
    assert data["item"] == "Foxes"
    assert core.executed == ["Start Radio"]


def test_action_search_backtracks_from_an_artist_to_its_album(paired: dict[str, str], core: FakeRoonCore) -> None:
    """Play Artist offers no Queue; the resolver pops it and finds Queue on the album."""
    code, data, err = json_out(["action", "--zone", "Zone One", "--search", "foxes", "--action", "Queue"], paired)
    assert code == 0, err
    assert data["action"] == "Queue"
    assert data["item"] == "Glorious (Deluxe)"
    assert core.executed == ["Queue"]


def test_play_search_type_album_enters_the_category(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play", "--zone", "Zone One", "--search", "test album", "--type", "album"], paired)
    assert code == 0, err
    assert data["action"] == "Play Now"
    assert core.executed == ["Play Now"]


def test_play_search_artist_prefers_the_album_play_over_shuffle(paired: dict[str, str], core: FakeRoonCore) -> None:
    """Play Artist offers only Shuffle and Start Radio; play descends to the album."""
    code, data, err = json_out(["play", "--zone", "Zone One", "--search", "foxes"], paired)
    assert code == 0, err
    assert data["action"] == "Play Now"
    assert data["item"] == "Glorious (Deluxe)"
    assert data["search_path"] == ["Foxes", "Glorious (Deluxe)"]
    assert core.executed == ["Play Now"]


def test_play_search_type_track_names_the_track_not_the_action(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The live Tracks group is an action_list per track, nested twice before Play Now."""
    code, data, err = json_out(["play", "--zone", "Zone One", "--search", "test album", "--type", "track"], paired)
    assert code == 0, err
    assert data["action"] == "Play Now"
    assert data["item"] == "Test Title"
    assert data["search_path"] == ["Test Title"]
    assert core.executed == ["Play Now"]


def test_play_search_type_needs_a_search(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["play", "--zone", "Zone One", "--type", "album", "Library"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "usage"


def test_play_search_type_missing_group_is_a_clear_error(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = run_cli(
        ["--dry-run", "play", "--zone", "Zone One", "--search", "let go for tonight", "--type", "playlist"], paired
    )
    assert code == 5
    assert json.loads(err)["error"]["code"] == "search_category_not_found"
    assert core.executed == []


def test_play_search_retries_an_empty_result_then_reports_it(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The Core answers No Results while its engine is busy, so one empty list is retried."""
    query = "zzzqqq nonesuch artist"
    core.search_sequences[query] = [[node("nothing", "No Results", "list", children=[])]]
    code, _out, err = json_out(["--dry-run", "play", "--zone", "Zone One", "--search", query], paired)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "no_search_results"
    assert len(_calls(core, "search")) == 4
    assert core.executed == []


def test_play_search_accepts_the_second_load_after_an_empty_one(paired: dict[str, str], core: FakeRoonCore) -> None:
    query = "test title"
    core.search_sequences[query] = [[node("nothing", "No Results", "list", children=[])], _christmas_roots()]
    code, data, err = json_out(
        ["--dry-run", "play", "--zone", "Zone One", "--search", query, "--type", "track"], paired
    )
    assert code == 0, err
    assert data["item"] == "Test Title (Remastered 1995)"
    assert core.executed == []


def test_play_search_retries_a_foreign_result_list(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The live defect: another client's search lands first, our results on the retry."""
    core.search_sequences[CHRISTMAS] = [foreign_search_roots(), _christmas_roots()]
    code, data, err = json_out(
        ["--dry-run", "play", "--zone", "Zone One", "--search", CHRISTMAS, "--type", "track"], paired
    )
    assert code == 0, err
    assert data["item"] == "Test Title (Remastered 1995)"
    assert len(_calls(core, "search")) == 2
    assert core.executed == []


def test_play_search_refuses_a_foreign_result_list_it_cannot_shake(paired: dict[str, str], core: FakeRoonCore) -> None:
    core.search_sequences[CHRISTMAS] = [foreign_search_roots()]
    code, _out, err = json_out(
        ["play", "--zone", "Zone One", "--search", CHRISTMAS, "--type", "track", "--action", "Queue"], paired
    )
    assert code == 5
    error = json.loads(err)["error"]
    assert error["code"] == "search_results_unrelated"
    assert error["details"]["returned"] == ["Lay Low"]
    assert core.executed == []
    assert _calls(core, "select_action") == []
    assert core.zone("zone-living")["queue_items_remaining"] == 3


def test_play_search_falls_back_to_the_top_hit_without_a_category_group(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    """No Tracks group, but the top hit is the track: resolve it and say so."""
    query = "fairytale of new york the pogues"
    title = "Fairytale of New York (feat. Katie Melua)"
    core.search_sequences[query] = [
        [
            node(
                "pogues-hit",
                title,
                "action_list",
                subtitle="The Pogues",
                children=[
                    node(
                        "pogues-self", title, "action_list", subtitle="The Pogues", children=play_actions("act-pogues")
                    )
                ],
            ),
            search_category("Albums", 2, [node("pogues-album", "Fairytale of New York", "list", children=[])]),
        ]
    ]
    code, data, err = json_out(
        ["--dry-run", "play", "--zone", "Zone One", "--search", query, "--type", "track"], paired
    )
    assert code == 0, err
    assert data["item"] == title
    assert data["warnings"] == ["the Core returned no Tracks group; resolved the top result instead"]
    assert core.executed == []


def test_play_warns_when_an_exclude_matches_nothing(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        [
            "--dry-run",
            "play",
            "--zone",
            "Zone One",
            "Library",
            "Long Tracks",
            "Track 2100",
            "--exclude-title",
            "No Such",
        ],
        paired,
    )
    assert code == 0, err
    assert data["warnings"] == ["--exclude-title 'No Such' matched no item"]
    assert core.executed == []


def test_play_search_category_error_names_the_groups_it_did_get(paired: dict[str, str], core: FakeRoonCore) -> None:
    """An album hit with no Tracks group is not a track; refuse and list the groups."""
    query = "test album test artist"
    core.search_sequences[query] = [
        [
            node("kob-only-hit", "Test Album", "list", subtitle="Test Artist", children=[]),
            search_category("Albums", 30, [node("kob-only-album", "Test Album", "list", children=[])]),
        ]
    ]
    code, _out, err = json_out(
        ["--dry-run", "play", "--zone", "Zone One", "--search", query, "--type", "track"], paired
    )
    assert code == 5
    error = json.loads(err)["error"]
    assert error["code"] == "search_category_not_found"
    assert error["details"]["groups"] == ["Albums"]
    assert core.executed == []


def test_play_search_fails_when_the_zone_never_shows_the_played_track(
    paired: dict[str, str], core: FakeRoonCore, monkeypatch
) -> None:
    """Selecting the action is not proof: the zone has to show the planned track."""
    from roonctl.cli import control

    monkeypatch.setattr(control, "SEARCH_VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(core, "_apply_browse_action", lambda *_args, **_kwargs: None)
    code, _out, err = json_out(["play", "--zone", "Office", "--search", "test title", "--type", "track"], paired)
    assert code == 9
    assert json.loads(err)["error"]["code"] == "action_not_verified"
    assert core.executed == ["Play Now"]


def test_volume_set_and_restore(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["volume", "--zone", "Zone One", "--set", "60"], paired)
    assert code == 0, err
    assert data["outputs"][0]["percent"] == 60
    assert data["outputs"][0]["before_percent"] == 42
    assert core.zone("zone-living")["outputs"][0]["volume"]["value"] == 60

    code, data, err = json_out(["volume", "--zone", "Zone One", "--set", "42"], paired)
    assert code == 0, err
    assert core.zone("zone-living")["outputs"][0]["volume"]["value"] == 42


def test_volume_relative(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["volume", "--zone", "Zone One", "--by", "-5"], paired)
    assert code == 0, err
    assert data["outputs"][0]["percent"] == 37
    assert core.zone("zone-living")["outputs"][0]["volume"]["value"] == 37


def test_volume_native_step(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["volume", "--zone", "Zone One", "--step", "+1"], paired)
    assert code == 0, err
    assert data["command"] == "step"
    assert core.zone("zone-living")["outputs"][0]["volume"]["value"] == 43


def test_volume_read(paired: dict[str, str]) -> None:
    code, data, err = json_out(["volume", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["outputs"][0]["percent"] == 42
    assert data["dry_run"] is False


def test_volume_dry_run_sends_nothing(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "volume", "--zone", "Zone One", "--set", "75"], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["outputs"][0]["target_percent"] == 75
    assert core.zone("zone-living")["outputs"][0]["volume"]["value"] == 42


def test_mute_toggle(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["mute", "toggle", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["outputs"][0]["how"] == "mute"
    assert data["target"]["outputs"][0]["mode"] == "on"
    assert core.zone("zone-living")["outputs"][0]["volume"]["is_muted"] is True

    code, data, err = json_out(["mute", "toggle", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["outputs"][0]["how"] == "unmute"
    assert data["target"]["outputs"][0]["mode"] == "off"
    assert core.zone("zone-living")["outputs"][0]["volume"]["is_muted"] is False


def test_mute_all_dry_run_uses_roon_how(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "mute", "on", "--all"], paired)
    assert code == 0, err
    assert data["target"]["how"] == "mute"
    assert data["scope"] == "all"
    assert not [name for name, _body in core.calls if name in {"mute", "mute_all"}]


def test_seek_absolute(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["seek", "--zone", "Zone One", "--to", "90"], paired)
    assert code == 0, err
    assert data["target"]["seconds"] == 90.0
    assert core.zone("zone-living")["seek_position"] == 90


def test_shuffle_toggle(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["shuffle", "toggle", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["shuffle"] is True
    assert core.zone("zone-living")["settings"]["shuffle"] is True


def test_loop_sets_mode(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["loop", "loop_one", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["loop"] == "loop_one"
    assert core.zone("zone-living")["settings"]["loop"] == "loop_one"


def test_auto_radio_off(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["auto-radio", "off", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["auto_radio"] is False
    assert core.zone("zone-living")["settings"]["auto_radio"] is False


def test_transfer(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["transfer", "--from", "Zone One", "--to", "Office"], paired)
    assert code == 0, err
    assert data["target"]["to"]["zone_id"] == "zone-office"
    assert _calls(core, "transfer_zone") == [
        {"from_zone_or_output_id": "zone-living", "to_zone_or_output_id": "zone-office"}
    ]


def test_group(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["group", "Zone One", "Office"], paired)
    assert code == 0, err
    assert data["target"]["output_ids"] == ["out-living", "out-office"]
    assert _calls(core, "group_outputs") == [{"output_ids": ["out-living", "out-office"]}]
    assert core.groups == [["out-living", "out-office"]]


def test_group_refuses_outputs_the_core_cannot_group(paired: dict[str, str], core: FakeRoonCore) -> None:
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
    code, _out, err = run_cli(["group", "Zone One", "Study"], paired)
    assert code == 7
    assert json.loads(err)["error"]["code"] == "not_groupable"
    assert _calls(core, "group_outputs") == []


def test_ungroup(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["ungroup", "Zone One", "Office"], paired)
    assert code == 0, err
    assert data["target"]["output_ids"] == ["out-living", "out-office"]
    assert _calls(core, "ungroup_outputs") == [{"output_ids": ["out-living", "out-office"]}]


def test_play_from_here(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-from-here", "12", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["queue_item_id"] == 12
    assert _calls(core, "play_from_here") == [{"zone_or_output_id": "zone-living", "queue_item_id": 12}]


def test_play_from_here_does_not_wait_for_a_reply(paired: dict[str, str], core: FakeRoonCore) -> None:
    """Roon sends no reply to play_from_here; a silent Core must not look like a timeout."""
    core.silent.add("play_from_here")
    code, data, err = json_out(["--timeout", "1", "play-from-here", "12", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["queue_item_id"] == 12
    assert _calls(core, "play_from_here") == [{"zone_or_output_id": "zone-living", "queue_item_id": 12}]


def test_play_from_here_verifies_the_now_playing_item(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _data, err = json_out(["play-from-here", "12", "--zone", "Zone One"], paired)
    assert code == 0, err
    zone = core.zone("zone-living")
    assert zone["state"] == "playing"
    assert zone["now_playing"]["three_line"]["line1"] == "Test Track Two"


def test_play_from_here_rejects_a_queue_position(paired: dict[str, str], core: FakeRoonCore) -> None:
    """A position such as 2 is not a queue_item_id; Roon ignores it silently."""
    code, _out, err = json_out(["play-from-here", "2", "--zone", "Zone One"], paired)
    assert code == 5, err
    error = json.loads(err)["error"]
    assert error["code"] == "queue_item_not_found"
    assert error["details"]["queue_item_id"] == 2
    assert error["details"]["valid_ids"] == [11, 12]
    assert "roonctl queue" in error["hint"]
    assert "11, 12" in error["hint"]
    assert _calls(core, "play_from_here") == []


def test_play_from_here_position_resolves_to_the_queue_item_id(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-from-here", "--position", "2", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"] == {"queue_item_id": 12, "position": 2}
    assert _calls(core, "play_from_here") == [{"zone_or_output_id": "zone-living", "queue_item_id": 12}]
    assert core.zone("zone-living")["now_playing"]["three_line"]["line1"] == "Test Track Two"


def test_play_from_here_position_past_the_end_exits_5(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = json_out(["play-from-here", "--position", "3", "--zone", "Zone One"], paired)
    assert code == 5, err
    error = json.loads(err)["error"]
    assert error["code"] == "queue_position_out_of_range"
    assert error["details"] == {"position": 3, "queue_size": 2, "valid_ids": [11, 12]}
    assert _calls(core, "play_from_here") == []


def test_play_from_here_validates_a_queue_item_beyond_row_1000(paired: dict[str, str], core: FakeRoonCore) -> None:
    """A queue of 2,500 rows is read to its end; row 1,501 is a valid target."""
    ids = core.seed_queue("zone-living", 2500)
    code, data, err = json_out(["play-from-here", str(ids[1500]), "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"] == {"queue_item_id": ids[1500]}
    assert _calls(core, "play_from_here") == [{"zone_or_output_id": "zone-living", "queue_item_id": ids[1500]}]
    assert core.zone("zone-living")["now_playing"]["three_line"]["line1"] == "Track 1501"


def test_play_from_here_position_2400_on_a_2500_row_queue(paired: dict[str, str], core: FakeRoonCore) -> None:
    ids = core.seed_queue("zone-living", 2500)
    code, data, err = json_out(["play-from-here", "--position", "2400", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"] == {"queue_item_id": ids[2399], "position": 2400}
    assert _calls(core, "play_from_here") == [{"zone_or_output_id": "zone-living", "queue_item_id": ids[2399]}]
    assert core.zone("zone-living")["now_playing"]["three_line"]["line1"] == "Track 2400"


def test_play_from_here_grows_the_window_when_the_core_under_reports_the_queue(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    """A stale queue length must not hide rows: a full reply grows the next read."""
    ids = core.seed_queue("zone-living", 2500)
    core.zone("zone-living")["queue_items_remaining"] = 900
    code, data, err = json_out(["play-from-here", str(ids[2400]), "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"] == {"queue_item_id": ids[2400]}


def test_play_from_here_position_past_the_end_reports_the_full_queue_size(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    core.seed_queue("zone-living", 2500)
    code, _out, err = json_out(["play-from-here", "--position", "2501", "--zone", "Zone One"], paired)
    assert code == 5, err
    error = json.loads(err)["error"]
    assert error["code"] == "queue_position_out_of_range"
    assert error["details"]["queue_size"] == 2500
    assert _calls(core, "play_from_here") == []


def test_play_from_here_needs_exactly_one_target(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = run_cli(["play-from-here", "--zone", "Zone One"], paired)
    assert code == 2
    message = json.loads(err)["error"]["message"]
    assert message == "pass a queue_item_id or --position N"
    code, _out, err = run_cli(["play-from-here", "11", "--position", "1", "--zone", "Zone One"], paired)
    assert code == 2
    assert "not both" in json.loads(err)["error"]["message"]
    assert _calls(core, "play_from_here") == []


def test_play_from_here_dry_run_resolves_and_sends_nothing(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "play-from-here", "--position", "2", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["target"] == {"queue_item_id": 12, "position": 2}
    assert _calls(core, "play_from_here") == []
    assert core.zone("zone-living")["now_playing"]["three_line"]["line1"] == "Test Title"


def test_play_from_here_fails_when_the_core_ignores_the_jump(
    paired: dict[str, str], core: FakeRoonCore, monkeypatch
) -> None:
    from roonctl import verify

    monkeypatch.setattr(verify, "VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(verify, "VERIFY_POLL", 0.01)
    core.ignore_play_from_here = True
    code, _out, err = json_out(["play-from-here", "12", "--zone", "Zone One"], paired)
    assert code == 9, err
    error = json.loads(err)["error"]
    assert error["code"] == "action_not_verified"
    assert "Test Track Two" in error["message"]
    assert _calls(core, "play_from_here") == [{"zone_or_output_id": "zone-living", "queue_item_id": 12}]


def test_pause_all(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _data, err = json_out(["pause-all"], paired)
    assert code == 0, err
    assert _calls(core, "pause_all") == [{}]


def test_standby_single_output(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["standby", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["output"]["output_id"] == "out-living"
    assert _calls(core, "standby") == [{"output_id": "out-living"}]


def _set_source_controls(core: FakeRoonCore, keys: tuple[str, ...]) -> None:
    core.zones[0]["outputs"][0]["source_controls"] = [
        {
            "control_key": key,
            "display_name": "Zone One",
            "status": "indeterminate",
            "supports_standby": True,
        }
        for key in keys
    ]


def test_toggle_standby_defaults_to_the_only_source_control(paired: dict[str, str], core: FakeRoonCore) -> None:
    _set_source_controls(core, ("1",))
    code, data, err = json_out(["toggle-standby", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["target"]["control_key"] == "1"
    assert _calls(core, "toggle_standby") == [{"output_id": "out-living", "control_key": "1"}]


def test_toggle_standby_requires_a_key_when_the_output_has_several(paired: dict[str, str], core: FakeRoonCore) -> None:
    _set_source_controls(core, ("1", "2"))
    code, _out, err = run_cli(["toggle-standby", "--zone", "Zone One"], paired)
    assert code == 2
    error = json.loads(err)["error"]
    assert error["code"] == "control_key_required"
    assert "1, 2" in error["hint"]
    assert _calls(core, "toggle_standby") == []


def test_toggle_standby_uses_an_explicit_key(paired: dict[str, str], core: FakeRoonCore) -> None:
    _set_source_controls(core, ("1", "2"))
    code, data, err = json_out(["toggle-standby", "--zone", "Zone One", "--control-key", "2"], paired)
    assert code == 0, err
    assert data["target"]["control_key"] == "2"
    assert _calls(core, "toggle_standby") == [{"output_id": "out-living", "control_key": "2"}]


def test_toggle_standby_without_a_source_control_is_unsupported(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = run_cli(["toggle-standby", "--zone", "Zone One"], paired)
    assert code == 7
    assert json.loads(err)["error"]["code"] == "no_source_control"
    assert _calls(core, "toggle_standby") == []


def test_toggle_standby_dry_run_defaults_and_sends_nothing(paired: dict[str, str], core: FakeRoonCore) -> None:
    _set_source_controls(core, ("1",))
    code, data, err = json_out(["--dry-run", "toggle-standby", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["target"]["control_key"] == "1"
    assert _calls(core, "toggle_standby") == []
    assert core.executed == []


def test_pause_dry_run(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "pause", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert _calls(core, "control") == []


def test_resume_sends_the_play_transport_control(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["resume", "--zone", "Zone One"], paired)
    assert code == 0, err
    assert data["dry_run"] is False
    assert _calls(core, "control")[0]["control"] == "play"


def test_ambiguous_duplicate_titles_hint_at_a_working_option(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["--dry-run", "play", "--zone", "Zone One", "Library", "Duplicates", "Test Dupe"], paired)
    assert code == 6
    error = json.loads(err)["error"]
    assert error["code"] == "ambiguous_item"
    assert "--match-subtitle" in error["hint"]
    assert "--index" in error["hint"]
    assert "replace the title" in error["hint"]
    assert [candidate["title"] for candidate in error["details"]["candidates"]] == ["Test Dupe", "Test Dupe"]


def test_match_subtitle_disambiguates_a_duplicate_title(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        [
            "action",
            "--zone",
            "Zone One",
            "Library",
            "Duplicates",
            "Test Dupe",
            "--match-subtitle",
            "Test Singer",
            "--action",
            "Queue",
        ],
        paired,
    )
    assert code == 0, err
    assert data["action"] == "Queue"
    assert [body["key"] for name, body in core.calls if name == "select_action"] == ["act-dupe-singer-queue"]


def test_index_disambiguates_by_position_within_one_command(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play", "--zone", "Zone One", "Library", "Duplicates", "--index", "1"], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert [body["key"] for name, body in core.calls if name == "select_action"] == ["act-dupe-singer-play"]


def test_filters_are_refused_with_search(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(
        ["--dry-run", "play", "--zone", "Zone One", "--search", "test album", "--match-title", "So"], paired
    )
    assert code == 2
    assert json.loads(err)["error"]["code"] == "invalid_filter"


def test_index_is_refused_with_search(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(
        ["--dry-run", "play", "--zone", "Zone One", "--search", "test album", "--index", "0"], paired
    )
    assert code == 2
    assert json.loads(err)["error"]["code"] == "invalid_filter"


def test_filters_are_refused_with_item_key(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(
        ["--dry-run", "play", "--zone", "Zone One", "--item-key", "library", "--match-title", "Library"], paired
    )
    assert code == 2
    assert json.loads(err)["error"]["code"] == "invalid_filter"
