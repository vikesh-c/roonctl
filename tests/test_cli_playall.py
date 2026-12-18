"""play-all through the real CLI: paging, filters, modes, shuffle and failures."""

from __future__ import annotations

import json
import time

from .fake_core import FakeRoonCore, foreign_search_roots, node, play_actions, search_category
from .helpers import json_out, run_cli

TRACKS = ["Library", "Long Tracks", "--match-title", "Track 210"]

# The live defect query and the two tracks the fake Core returns for it.
QUERY = "test track"
RIGHT_TRACK = "Test Track (Remastered 1995)"
OTHER_TRACK = "Other Track"


def _calls(core: FakeRoonCore, method: str) -> list[dict]:
    return [body for name, body in core.calls if name == method]


def _right_roots() -> list[dict]:
    """Our query's list: a matching top hit, then a Tracks group with two rows."""
    return [
        node(
            "right-hit",
            RIGHT_TRACK,
            "action_list",
            subtitle="Test Artist",
            children=[
                node(
                    "right-hit-self",
                    RIGHT_TRACK,
                    "action_list",
                    subtitle="Test Artist",
                    children=play_actions("act-right"),
                )
            ],
        ),
        search_category(
            "Tracks",
            2,
            [
                node(
                    "right-track-1",
                    RIGHT_TRACK,
                    "action_list",
                    subtitle="Test Artist",
                    children=play_actions("act-right-1"),
                ),
                node(
                    "right-track-2",
                    OTHER_TRACK,
                    "action_list",
                    subtitle="Test Artist",
                    children=play_actions("act-right-2"),
                ),
            ],
        ),
    ]


def _action_keys(core: FakeRoonCore, suffix: str) -> list[str]:
    return [
        str(body["key"] if name == "select_action" else body["item_key"])
        for name, body in core.calls
        if isinstance(body, dict)
        and name in {"select_action", "browse"}
        and str(body.get("key") or body.get("item_key") or "").endswith(suffix)
    ]


def test_play_all_dry_run_reads_every_page_and_sends_nothing(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "play-all", "--zone", "Zone One", *TRACKS], paired)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["executed"] is False
    assert data["matched"] == 4
    assert data["selected"] == 4
    assert [item["title"] for item in data["items"]] == [f"Track {index}" for index in range(2100, 2104)]
    assert core.executed == []


def test_play_all_plays_the_first_track_then_queues_the_rest(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-all", "--zone", "Zone One", *TRACKS], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert core.executed == ["Play Now", "Queue", "Queue", "Queue"]


def test_play_all_queue_mode_never_replaces_the_queue(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-all", "--zone", "Zone One", *TRACKS, "--action", "Queue"], paired)
    assert code == 0, err
    assert data["action"] == "queue"
    assert core.executed == ["Queue"] * 4


def test_play_all_add_next_mode_sends_in_reverse(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-all", "--zone", "Zone One", *TRACKS, "--action", "Add Next"], paired)
    assert code == 0, err
    assert data["action"] == "add-next"
    assert core.executed == ["Add Next"] * 4
    assert _action_keys(core, "-next") == [f"act-long-{index}-next" for index in range(2103, 2099, -1)]


def test_play_all_accepts_the_documented_hyphenated_add_next(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "play-all", "--zone", "Zone One", *TRACKS, "--action", "add-next"], paired)
    assert code == 0, err
    assert data["action"] == "add-next"
    assert [item["action"] for item in data["items"]] == ["Add Next"] * 4
    assert core.executed == []


def test_play_all_explicit_play_now_then_queue_matches_the_default(paired: dict[str, str]) -> None:
    command = ["--dry-run", "play-all", "--zone", "Zone One", *TRACKS]
    code, default, err = json_out(command, paired)
    assert code == 0, err
    code, explicit, err = json_out([*command, "--action", "play-now-then-queue"], paired)
    assert code == 0, err
    assert explicit == default


def test_play_all_usage_error_lists_every_mode(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["play-all", "--zone", "Zone One", "Library", "Tracks", "--action", "shuffle"], paired)
    assert code == 2
    message = json.loads(err)["error"]["message"]
    for mode in ("play-now-then-queue", "queue", "add-next"):
        assert mode in message


def test_play_all_shuffle_limit_applies_after_the_matched_set(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["--dry-run", "play-all", "--zone", "Zone One", *TRACKS, "--shuffle", "--limit", "2"], paired
    )
    assert code == 0, err
    assert data["matched"] == 4
    assert data["selected"] == 2
    assert data["shuffle"] is True
    assert {item["title"] for item in data["items"]} <= {f"Track {index}" for index in range(2100, 2104)}


def test_play_all_reports_items_it_cannot_queue(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["--dry-run", "play-all", "--zone", "Zone One", "Library", "Mixed"], paired)
    assert code == 0, err
    assert [item["playable"] for item in data["items"]] == [True, False]
    assert data["items"][1]["reason"] == "action_not_found"
    assert data["complete"] is False


def test_play_all_executes_only_the_playable_prefix(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["play-all", "--zone", "Zone One", "Library", "Mixed"], paired)
    assert code == 0, err
    assert core.executed == ["Play Now"]
    assert data["complete"] is False


def test_play_all_refuses_a_first_item_it_cannot_play(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, _out, err = run_cli(["play-all", "--zone", "Zone One", "Library", "Queue Only"], paired)
    assert code == 7
    error = json.loads(err)["error"]
    assert error["code"] == "first_item_not_playable"
    assert core.executed == []


def test_play_all_no_match_lists_the_fields_it_saw(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(
        ["--dry-run", "play-all", "--zone", "Zone One", "Library", "Mixed", "--match", "nobody"], paired
    )
    assert code == 5
    error = json.loads(err)["error"]
    assert error["code"] == "no_items_matched"
    assert "subtitle" in error["details"]["available_fields"]


def test_play_all_search_track_category(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(
        ["--dry-run", "play-all", "--zone", "Zone One", "--search", "test album", "--type", "track"], paired
    )
    assert code == 0, err
    assert data["source"]["hierarchy"] == "search"
    assert [item["title"] for item in data["items"]] == ["Test Title"]


def test_play_all_search_refuses_a_foreign_list_it_cannot_shake(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The 0.2.1 guard: another client's list is never fed to play-all."""
    core.search_sequences[QUERY] = [foreign_search_roots()]
    code, _out, err = json_out(["play-all", "--zone", "Office", "--search", QUERY, "--type", "track"], paired)
    assert code == 5
    error = json.loads(err)["error"]
    assert error["code"] == "search_results_unrelated"
    assert error["details"]["returned"] == ["Lay Low"]
    assert len(_calls(core, "search")) == 4
    assert core.executed == []
    assert core.zone("zone-office")["queue_items_remaining"] == 0


def test_play_all_search_retries_a_foreign_list_then_plays(paired: dict[str, str], core: FakeRoonCore) -> None:
    """A foreign list on the first load is retried; the next load is played."""
    core.search_sequences[QUERY] = [foreign_search_roots(), _right_roots()]
    code, data, err = json_out(["play-all", "--zone", "Office", "--search", QUERY, "--type", "track"], paired)
    assert code == 0, err
    # One retried planning load plus the re-read before acting.
    assert len(_calls(core, "search")) == 3
    assert [item["title"] for item in data["items"]] == [RIGHT_TRACK, OTHER_TRACK]
    assert core.executed == ["Play Now", "Queue"]
    assert data["state_after"] == "playing"
    assert core.zone("zone-office")["now_playing"]["three_line"]["line1"] == RIGHT_TRACK


def test_play_all_search_refuses_a_foreign_list_on_the_second_load(paired: dict[str, str], core: FakeRoonCore) -> None:
    """The live race: our list plans the run, another client's list arrives before it acts."""
    core.search_sequences[QUERY] = [_right_roots(), foreign_search_roots()]
    code, _out, err = json_out(["play-all", "--zone", "Office", "--search", QUERY, "--type", "track"], paired)
    assert code == 5
    error = json.loads(err)["error"]
    assert error["code"] == "search_results_unrelated"
    assert error["details"]["returned"] == ["Lay Low"]
    assert core.executed == []
    assert core.zone("zone-office")["queue_items_remaining"] == 0


def test_play_all_search_live_path_acts_on_exactly_the_dry_run_selection(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    """The rows the dry run reports are the rows the real run selects, in that order."""
    core.search_sequences[QUERY] = [_right_roots()]
    command = ["play-all", "--zone", "Office", "--search", QUERY, "--type", "track"]
    code, dry, err = json_out(["--dry-run", *command], paired)
    assert code == 0, err
    planned = [item["title"] for item in dry["items"] if item["playable"]]
    assert planned == [RIGHT_TRACK, OTHER_TRACK]
    assert core.executed == []

    code, live, err = json_out(command, paired)
    assert code == 0, err
    assert [item["title"] for item in live["items"] if item["playable"]] == planned
    assert core.executed == ["Play Now", "Queue"]
    assert core.queue_titles("zone-office") == planned
    assert core.zone("zone-office")["now_playing"]["three_line"]["line1"] == planned[0]


def test_play_all_search_refuses_a_row_that_is_gone_before_it_acts(paired: dict[str, str], core: FakeRoonCore) -> None:
    """A list that is still ours but lost a planned row must not be acted on by key."""
    shortened = _right_roots()
    shortened[1]["children"] = shortened[1]["children"][:1]
    core.search_sequences[QUERY] = [_right_roots(), shortened]
    code, _out, err = json_out(["play-all", "--zone", "Office", "--search", QUERY, "--type", "track"], paired)
    assert code == 5
    error = json.loads(err)["error"]
    assert error["code"] == "search_results_changed"
    assert error["details"]["item"] == OTHER_TRACK
    assert core.executed == []


def test_play_all_search_fails_when_the_zone_plays_another_item(
    paired: dict[str, str], core: FakeRoonCore, monkeypatch
) -> None:
    """The accepted action is not proof: a zone showing a foreign track must fail."""
    from roonctl.cli import playall

    monkeypatch.setattr(playall, "PLAY_ALL_PLAY_NOW_TIMEOUT", 0.05)
    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_POLL", 0.01)

    def wrong_play(_body: dict, _action: str, _item: dict) -> None:
        zone = core.zone("zone-office")
        zone["state"] = "playing"
        zone["now_playing"] = {"three_line": {"line1": "Lay Low", "line2": "Lil Skies", "line3": ""}}

    monkeypatch.setattr(core, "_apply_browse_action", wrong_play)
    core.search_sequences[QUERY] = [_right_roots()]
    code, _out, err = json_out(["play-all", "--zone", "Office", "--search", QUERY, "--type", "track"], paired)
    assert code == 9
    error = json.loads(err)["error"]
    assert error["code"] == "action_not_verified"
    assert error["details"]["planned"] == [RIGHT_TRACK]
    assert core.executed == ["Play Now"]


def test_play_all_queue_mode_fails_when_the_queue_does_not_grow(
    paired: dict[str, str], core: FakeRoonCore, monkeypatch
) -> None:
    from roonctl.cli import playall

    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_POLL", 0.01)
    monkeypatch.setattr(core, "_apply_browse_action", lambda *_args, **_kwargs: None)
    core.search_sequences[QUERY] = [_right_roots()]
    code, _out, err = json_out(
        ["play-all", "--zone", "Office", "--search", QUERY, "--type", "track", "--action", "Queue"], paired
    )
    assert code == 9
    error = json.loads(err)["error"]
    assert error["code"] == "action_not_verified"
    assert "of 2 items" in error["details"]["missing"]
    assert core.executed == ["Queue", "Queue"]


def test_play_all_rejects_search_with_a_path(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(
        ["--dry-run", "play-all", "--zone", "Zone One", "Library", "--search", "test album"], paired
    )
    assert code == 2
    assert json.loads(err)["error"]["code"] == "usage"


def test_play_all_rejects_type_without_search(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["--dry-run", "play-all", "--zone", "Zone One", "--type", "track"], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "usage"


def test_play_all_human_output_marks_the_dry_run(paired: dict[str, str]) -> None:
    code, out, err = run_cli(["--human", "--dry-run", "play-all", "--zone", "Zone One", *TRACKS], paired)
    assert code == 0, err
    assert "Matched 4; selected 4" in out
    assert "Dry run: no state-changing request was sent." in out


def test_play_all_waits_for_a_late_play_now_replacement_before_queueing(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    """A Core can commit Play Now's queue replacement after later Queue selections.

    The fake applies the replacement on the next zone read. A command that queues the
    rest straight after Play Now would lose all three rows to the replacement.
    """
    core.defer_play_now = True
    code, data, err = json_out(["play-all", "--zone", "Zone One", *TRACKS], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert core.executed == ["Play Now", "Queue", "Queue", "Queue"]
    assert core.queue_titles("zone-living") == [f"Track {index}" for index in range(2100, 2104)]
    assert core.zone("zone-living")["queue_items_remaining"] == 4


def test_play_all_sends_no_queue_actions_when_play_now_never_lands(
    paired: dict[str, str], core: FakeRoonCore, monkeypatch
) -> None:
    """If the replacing play is not visible, stop before appending rather than guess."""
    from roonctl.cli import playall

    monkeypatch.setattr(playall, "PLAY_ALL_PLAY_NOW_TIMEOUT", 0.05)
    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_POLL", 0.01)
    monkeypatch.setattr(core, "_apply_browse_action", lambda *_args, **_kwargs: None)
    code, _out, err = json_out(["play-all", "--zone", "Zone One", *TRACKS], paired)
    assert code == 9
    error = json.loads(err)["error"]
    assert error["code"] == "action_not_verified"
    assert error["details"]["planned"] == ["Track 2100"]
    assert core.executed == ["Play Now"]


def test_play_all_warns_when_an_exclude_matches_nothing(paired: dict[str, str]) -> None:
    code, data, err = json_out(
        ["--dry-run", "play-all", "--zone", "Zone One", *TRACKS, "--exclude-title", "No Such Track"], paired
    )
    assert code == 0, err
    assert data["warnings"] == ["--exclude-title 'No Such Track' matched no item"]


def test_play_all_warns_when_a_regex_exclude_matches_nothing(paired: dict[str, str]) -> None:
    """The live case: a literal title read as a regex because --regex covers every filter."""
    code, data, err = json_out(
        ["--dry-run", "play-all", "--zone", "Zone One", *TRACKS, "--regex", "--exclude-title", "Track 2100. (Mix)"],
        paired,
    )
    assert code == 0, err
    assert data["warnings"] == ["--exclude-title 'Track 2100. (Mix)' matched no item"]


def test_play_all_human_output_prints_the_warning(paired: dict[str, str]) -> None:
    code, out, err = run_cli(
        ["--human", "--dry-run", "play-all", "--zone", "Zone One", *TRACKS, "--exclude-title", "No Such Track"],
        paired,
    )
    assert code == 0, err
    assert "Warning: --exclude-title 'No Such Track' matched no item" in out


def _track_level(prefix: str, count: int) -> dict:
    """A browse level of ``count`` tracks, each with its own action menu."""
    return node(
        prefix,
        "Big Tracks",
        "list",
        children=[
            node(
                f"{prefix}-{index}",
                f"Big Track {index:04d}",
                "action_list",
                subtitle="Test Artist",
                children=play_actions(f"act-{prefix}-{index}"),
            )
            for index in range(count)
        ],
    )


def test_play_all_survives_a_core_that_trims_a_large_queue(
    paired: dict[str, str], core: FakeRoonCore, monkeypatch
) -> None:
    """Roon trims the front of an oversized queue while adds arrive quickly.

    The live library-sized run lost rows to that maintenance and then failed
    verification forever: a queue count can never reach the plan once the Core
    trims. The run must verify and report the shortfall honestly, not exit 9.
    """
    monkeypatch.setattr("roonctl.playall.PLAY_ALL_BATCH_PAUSE", 0.0, raising=False)  # pacing has its own test
    core.extra_library = [_track_level("big", 250)]
    core.trim_queue_after = 100
    core.trim_queue_loss = 2
    code, data, err = json_out(["play-all", "--zone", "Zone One", "Library", "Big Tracks"], paired)
    assert code == 0, err
    assert data["executed"] is True
    assert data["state_after"] == "playing"
    titles = core.queue_titles("zone-living")
    assert len(titles) == 248
    assert titles[0] == "Big Track 0000"  # the playing row survives the trim
    assert "Big Track 0001" not in titles
    assert core.zone("zone-living")["queue_items_remaining"] == 248
    assert "the Core's queue holds 248 of the 250 planned items; it trimmed 2 itself" in data["warnings"]


def test_play_all_fails_when_the_zone_ends_stopped_showing_the_track(
    paired: dict[str, str], core: FakeRoonCore, monkeypatch
) -> None:
    """A stopped zone is not a verified play, even when it still names the track.

    The live incident ended with the zone stopped and the command not saying so.
    """
    from roonctl.cli import playall

    monkeypatch.setattr(playall, "PLAY_ALL_PLAY_NOW_TIMEOUT", 0.05)
    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_POLL", 0.01)
    apply_action = core._apply_browse_action

    def stopped_after(body: dict, action: str, item: dict) -> None:
        apply_action(body, action, item)
        core.zone("zone-office")["state"] = "stopped"

    monkeypatch.setattr(core, "_apply_browse_action", stopped_after)
    core.search_sequences[QUERY] = [_right_roots()]
    code, _out, err = json_out(["play-all", "--zone", "Office", "--search", QUERY, "--type", "track"], paired)
    assert code == 9
    error = json.loads(err)["error"]
    assert error["code"] == "action_not_verified"
    assert error["details"]["state"] == "stopped"
    assert "not playing" in str(error["details"]["missing"])


def test_play_all_refuses_an_oversized_selection_before_sending_anything(
    paired: dict[str, str], core: FakeRoonCore
) -> None:
    """Above the safety cap the command fails before a single action leaves."""
    core.extra_library = [_track_level("huge", 5001)]
    code, _out, err = json_out(["play-all", "--zone", "Zone One", "Library", "Big Tracks"], paired)
    assert code == 2
    error = json.loads(err)["error"]
    assert error["code"] == "usage"
    assert "5001 items" in error["message"]
    assert "--limit 5000" in str(error["hint"])
    assert core.executed == []


def test_play_all_paces_a_multi_burst_run(paired: dict[str, str], core: FakeRoonCore, monkeypatch) -> None:
    """Queue adds go out in paced bursts, not as fast as the socket allows."""
    monkeypatch.setattr("roonctl.playall.PLAY_ALL_BATCH_PAUSE", 0.25, raising=False)
    core.extra_library = [_track_level("paced", 25)]
    started = time.monotonic()
    code, _data, err = json_out(["play-all", "--zone", "Zone One", "Library", "Big Tracks"], paired)
    elapsed = time.monotonic() - started
    assert code == 0, err
    # 25 items leave three bursts: two pauses of 0.25 s are guaranteed.
    assert elapsed >= 0.5
