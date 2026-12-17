"""Regressions for the defects a live stress test found on a real Core.

Each test is named after the defect it covers, and each one failed against 1.0.3.
The shapes are the live ones: album track rows carry their track number while the
zone does not, a level opens with its own Play Album/Artist/Playlist row, a Core
answers an unknown image_key with silence, and a second registration closes the
first socket.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from roonctl.config import CoreConfig, Settings, save
from roonctl.discovery import Discovery
from roonctl.errors import RefusedError
from roonctl.moo import MooMessage
from roonctl.schemas import SCHEMAS
from roonctl.services import call, sniff_image_type
from roonctl.sood import CoreAnnouncement
from roonctl.tokens import TokenStore

from .fake_core import TOKEN, FakeRoonCore, node, play_actions
from .helpers import json_out


def _env(tmp_path: Path, core: FakeRoonCore) -> dict[str, str]:
    config = tmp_path / "config.toml"
    save(
        Settings(
            path=config,
            default_core="test",
            timeout=5.0,
            cores={"test": CoreConfig(name="test", host=core.host, port=core.port)},
        )
    )
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set("core-test-0001", TOKEN)
    return {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tokens.path)}


def _run_core(tmp_path: Path, **options: object) -> Iterator[tuple[FakeRoonCore, dict[str, str]]]:
    server = FakeRoonCore(**options).start()  # type: ignore[arg-type]
    try:
        yield server, _env(tmp_path, server)
    finally:
        server.stop()
        assert server.internal_errors == [], server.internal_errors


def _stress_library() -> list[dict[str, Any]]:
    """The level shapes that broke play-all: an album, a playlist and an artist.

    Every track row is titled the way Roon titles it ("1. Rehab"), and every level
    opens with the row that plays the whole level.
    """
    album = node(
        "stress-btb",
        "Back To Black",
        "action_list",
        subtitle="Amy Winehouse",
        children=[
            node("stress-btb-play", "Play Album", "action_list", children=play_actions("act-btb")),
            node(
                "stress-rehab", "1. Rehab", "action_list", subtitle="Amy Winehouse", children=play_actions("act-rehab")
            ),
            node(
                "stress-youknow",
                "2. You Know I'm No Good",
                "action_list",
                subtitle="Amy Winehouse",
                children=play_actions("act-youknow"),
            ),
            node(
                "stress-jones",
                "3. Me & Mr Jones",
                "action_list",
                subtitle="Amy Winehouse",
                children=play_actions("act-jones"),
            ),
        ],
    )
    playlist = node(
        "stress-playlist",
        "Late Night",
        "list",
        children=[
            node("stress-playlist-play", "Play Playlist", "action_list", children=play_actions("act-playlist")),
            node("stress-pl-1", "Dreams", "action_list", subtitle="Fleetwood Mac", children=play_actions("act-pl-1")),
            node(
                "stress-pl-2", "Everywhere", "action_list", subtitle="Fleetwood Mac", children=play_actions("act-pl-2")
            ),
            node(
                "stress-pl-3", "The Chain", "action_list", subtitle="Fleetwood Mac", children=play_actions("act-pl-3")
            ),
        ],
    )
    artist = node(
        "stress-artist",
        "Amy Winehouse",
        "list",
        children=[
            node("stress-artist-play", "Play Artist", "action"),
            album,
            node(
                "stress-frank",
                "Frank",
                "action_list",
                subtitle="Amy Winehouse",
                children=[
                    node("stress-frank-play", "Play Album", "action_list", children=play_actions("act-frank")),
                    node(
                        "stress-frank-1",
                        "1. Intro",
                        "action_list",
                        subtitle="Amy Winehouse",
                        children=play_actions("act-intro"),
                    ),
                ],
            ),
        ],
    )
    return [
        node(
            "stress",
            "Stress",
            children=[
                node("stress-albums", "Albums", children=[album]),
                node("stress-playlists", "Playlists", children=[playlist]),
                node("stress-artists", "Artists", children=[artist]),
            ],
        )
    ]


@pytest.fixture
def stress(tmp_path: Path) -> Iterator[tuple[FakeRoonCore, dict[str, str]]]:
    yield from _run_core(tmp_path, extra_library=_stress_library())


# -- D1 ----------------------------------------------------------------------


def test_d1_play_all_on_an_album_matches_the_bare_track_title(stress: tuple[FakeRoonCore, dict[str, str]]) -> None:
    """The zone shows "Rehab", the browse row "1. Rehab": the album path must still verify."""
    core, env = stress
    code, data, err = json_out(
        ["play-all", "--zone", "Zone One", "Library", "Stress", "Albums", "Back To Black", "--limit", "2", "--json"],
        env,
    )
    assert code == 0, err
    assert data["selected"] == 2
    assert data["playable"] == 2
    assert core.queue_titles("zone-living") == ["Rehab", "You Know I'm No Good"]
    assert core.zone("zone-living")["now_playing"]["three_line"]["line1"] == "Rehab"


def test_d1_play_all_still_fails_when_nothing_plays(stress: tuple[FakeRoonCore, dict[str, str]], monkeypatch) -> None:
    """Folding titles must not turn a Core that played nothing into a success."""
    from roonctl.cli import playall

    monkeypatch.setattr(playall, "PLAY_ALL_PLAY_NOW_TIMEOUT", 0.05)
    monkeypatch.setattr(playall, "PLAY_ALL_VERIFY_POLL", 0.01)
    core, env = stress
    core.ignore_browse_play = True
    code, _out, err = json_out(
        ["play-all", "--zone", "Zone One", "Library", "Stress", "Albums", "Back To Black", "--limit", "1", "--json"],
        env,
    )
    assert code == 9
    assert json.loads(err)["error"]["code"] == "action_not_verified"


# -- D2 ----------------------------------------------------------------------


def test_d2_play_all_on_an_album_skips_the_play_album_row(stress: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = stress
    code, data, err = json_out(
        ["play-all", "--zone", "Zone One", "Library", "Stress", "Albums", "Back To Black", "--limit", "2", "--json"],
        env,
    )
    assert code == 0, err
    assert "stress-btb-play" not in [item["item_key"] for item in data["items"]]
    assert [item["reason"] for item in data["skipped"]] == ["level_action"]
    assert data["skipped"][0]["title"] == "Play Album"
    assert len(core.queue_titles("zone-living")) == 2


def test_d2_play_all_on_a_playlist_holds_the_limit(stress: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = stress
    code, data, err = json_out(
        ["play-all", "--zone", "Zone One", "Library", "Stress", "Playlists", "Late Night", "--limit", "2", "--json"],
        env,
    )
    assert code == 0, err
    assert data["selected"] == 2
    assert core.queue_titles("zone-living") == ["Dreams", "Everywhere"]


def test_d2_play_all_on_an_artist_skips_the_play_artist_action(stress: tuple[FakeRoonCore, dict[str, str]]) -> None:
    _core, env = stress
    code, data, err = json_out(
        ["play-all", "--zone", "Zone One", "Library", "Stress", "Artists", "Amy Winehouse", "--limit", "1", "--json"],
        env,
    )
    assert code == 0, err
    assert data["items"][0]["title"] == "Back To Black"
    assert data["skipped"][0]["title"] == "Play Artist"


# -- D3 ----------------------------------------------------------------------


def test_d3_image_reports_the_bytes_the_core_sent(tmp_path: Path, stress: tuple[FakeRoonCore, dict[str, str]]) -> None:
    """A PNG request that Roon answers with the original JPEG must say JPEG."""
    _core, env = stress
    out = tmp_path / "cover.png"
    code, data, err = json_out(["image", "--key", "img-kob", "--image-format", "image/png", "--out", str(out)], env)
    assert code == 0, err
    assert data["content_type"] == "image/jpeg"
    assert data["requested_content_type"] == "image/png"
    assert data["warnings"] and "image/jpeg" in data["warnings"][0]
    assert out.read_bytes().startswith(b"\xff\xd8\xff")


def test_d3_image_does_not_warn_when_the_format_matches(
    tmp_path: Path, stress: tuple[FakeRoonCore, dict[str, str]]
) -> None:
    _core, env = stress
    out = tmp_path / "cover.jpg"
    code, data, err = json_out(["image", "--key", "img-kob", "--out", str(out)], env)
    assert code == 0, err
    assert data["content_type"] == "image/jpeg"
    assert "warnings" not in data


# -- D4 ----------------------------------------------------------------------


def test_d4_a_command_retries_its_registration(tmp_path: Path) -> None:
    """The Core closes the newer socket; the command re-registers instead of exiting 3."""
    for core, env in _run_core(tmp_path, close_first_registrations=1):
        code, data, err = json_out(["zones"], env)
        assert code == 0, err
        assert [zone["display_name"] for zone in data] == ["Zone One", "Office"]
        assert core.registration_attempts >= 2


# -- D5 ----------------------------------------------------------------------


@pytest.fixture
def live_core(tmp_path: Path) -> Iterator[tuple[FakeRoonCore, dict[str, str]]]:
    yield from _run_core(tmp_path)


def test_d5_loop_next_sets_the_next_mode(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = live_core
    assert core.zone("zone-living")["settings"]["loop"] == "disabled"
    code, data, err = json_out(["loop", "next", "--zone", "Zone One"], env)
    assert code == 0, err
    assert data["target"] == {"loop": "loop", "before": "disabled", "requested": "next"}
    assert core.zone("zone-living")["settings"]["loop"] == "loop"

    code, data, err = json_out(["loop", "next", "--zone", "Zone One"], env)
    assert code == 0, err
    assert data["target"]["loop"] == "loop_one"
    assert core.zone("zone-living")["settings"]["loop"] == "loop_one"


# -- D6 ----------------------------------------------------------------------


def test_d6_seek_refuses_a_target_past_the_track(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = live_core
    code, _out, err = json_out(["seek", "--to", "9999", "--zone", "Zone One"], env)
    assert code == 2
    error = json.loads(err)["error"]
    assert error["code"] == "usage"
    assert "562" in error["message"]
    assert [name for name, _body in core.calls if name == "seek"] == []
    assert core.zone("zone-living")["now_playing"]["three_line"]["line1"] == "Test Title"


def test_d6_seek_refuses_a_negative_target(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = live_core
    code, _out, _err = json_out(["seek", "--to", "-5", "--zone", "Zone One"], env)
    assert code == 2
    assert [name for name, _body in core.calls if name == "seek"] == []


def test_d6_seek_inside_the_track_still_works(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = live_core
    code, data, err = json_out(["seek", "--to", "30", "--zone", "Zone One"], env)
    assert code == 0, err
    assert data["target"]["target_seconds"] == 30.0
    assert [name for name, _body in core.calls if name == "seek"] == ["seek"]


# -- D7 ----------------------------------------------------------------------


def test_d7_pair_dry_run_writes_no_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = FakeRoonCore().start()
    try:
        announcement = CoreAnnouncement(
            host=core.host, port=core.port, display_name="Test Core", core_id="core-test-0001"
        )
        report = Discovery(
            cores=[announcement],
            sources={},
            interfaces=[],
            tailscale_peers=[],
            duration_ms=1,
            hosts_scanned=1,
        )
        monkeypatch.setattr("roonctl.discovery.probe", lambda *_args, **_kwargs: report)
        config = tmp_path / "config.toml"
        env = {
            "ROONCTL_CONFIG": str(config),
            "ROONCTL_TOKENS": str(tmp_path / "tokens.json"),
        }
        code, data, err = json_out(["pair", "--dry-run", "--json"], env)
        assert code == 0, err
        assert data["dry_run"] is True
        assert data["paired"] is False
        assert not config.exists()
        assert not (tmp_path / "tokens.json").exists()
    finally:
        core.stop()


# -- D8 ----------------------------------------------------------------------


def test_d8_path_play_verifies_the_zone(stress: tuple[FakeRoonCore, dict[str, str]], monkeypatch) -> None:
    """A path play the Core ignores must fail instead of reporting executed: true."""
    from roonctl import verify

    monkeypatch.setattr(verify, "VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(verify, "VERIFY_POLL", 0.01)
    core, env = stress
    core.ignore_browse_play = True
    code, _out, err = json_out(
        ["play", "--zone", "Zone One", "Library", "Stress", "Albums", "Back To Black", "1. Rehab"], env
    )
    assert code == 9
    assert json.loads(err)["error"]["code"] == "action_not_verified"


def test_d8_path_play_still_succeeds_when_the_core_plays(stress: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = stress
    code, data, err = json_out(
        ["play", "--zone", "Zone One", "Library", "Stress", "Albums", "Back To Black", "1. Rehab"], env
    )
    assert code == 0, err
    assert data["executed"] is True
    assert core.zone("zone-living")["now_playing"]["three_line"]["line1"] == "Rehab"
    code, data, err = json_out(
        [
            "action",
            "--zone",
            "Zone One",
            "Library",
            "Stress",
            "Albums",
            "Back To Black",
            "2. You Know I'm No Good",
            "--action",
            "Queue",
        ],
        env,
    )
    assert code == 0, err
    assert data["action"] == "Queue"
    assert "You Know I'm No Good" in core.queue_titles("zone-living")


# -- D9 ----------------------------------------------------------------------


def test_d9_image_timeout_names_the_key(tmp_path: Path) -> None:
    for _core, env in _run_core(tmp_path, silent_images=True):
        code, _out, err = json_out(
            ["image", "--key", "deadbeef", "--out", str(tmp_path / "x.jpg"), "--timeout", "0.5"], env
        )
        assert code == 8
        error = json.loads(err)["error"]
        assert error["code"] == "image_unavailable"
        assert "deadbeef" in error["message"]
        assert "art --zone" in (error.get("hint") or "")
        assert not (tmp_path / "x.jpg").exists()


# -- D11 ---------------------------------------------------------------------


def test_d11_ambiguous_title_with_index_names_the_way_out(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    _core, env = live_core
    code, _out, err = json_out(
        ["play", "--zone", "Zone One", "Library", "Duplicates", "Test Dupe", "--index", "1", "--dry-run"], env
    )
    assert code == 6
    error = json.loads(err)["error"]
    assert "--match-title" in (error.get("hint") or "")


# -- D12 ---------------------------------------------------------------------


def test_d12_an_invalid_item_key_explains_the_browse_session() -> None:
    class StubConnection:
        def request(self, *_args: object, **_kwargs: object) -> MooMessage:
            return MooMessage(verb="COMPLETE", name="InvalidItemKey", request_id=1, body={})

    with pytest.raises(RefusedError) as excinfo:
        call(StubConnection(), "com.roonlabs.browse:1/browse", timeout=1.0)  # type: ignore[arg-type]
    assert excinfo.value.code == "core_refused"
    assert "browse session" in (excinfo.value.hint or "")


def test_d12_a_dry_run_does_not_claim_an_unchecked_item_key(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    _core, env = live_core
    code, data, err = json_out(
        ["play", "--zone", "Zone One", "--item-key", "3922:0", "--item-hint", "action", "--dry-run"], env
    )
    assert code == 0, err
    assert data["executed"] is False
    assert data["warnings"] and "cannot check" in data["warnings"][0]


# -- D13 ---------------------------------------------------------------------


def test_d13_pause_all_dry_run_names_the_zones(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = live_core
    code, data, err = json_out(["pause-all", "--dry-run"], env)
    assert code == 0, err
    assert data["target"]["scope"] == "all"
    assert [zone["display_name"] for zone in data["target"]["zones"]] == ["Zone One", "Office"]
    assert [name for name, _body in core.calls if name == "pause_all"] == []


def test_d13_pause_all_says_zone_does_not_narrow_it(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    _core, env = live_core
    code, data, err = json_out(["pause-all", "--zone", "Zone One", "--dry-run"], env)
    assert code == 0, err
    assert data["target"]["scope"] == "all"
    assert data["warnings"] and "does not narrow" in data["warnings"][0]


# -- D14 ---------------------------------------------------------------------


def test_d14_action_result_schema_validates_action_output(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    _core, env = live_core
    code, data, err = json_out(
        ["action", "--zone", "Zone One", "--search", "test title", "--type", "track", "--action", "Queue", "--dry-run"],
        env,
    )
    assert code == 0, err
    schema = SCHEMAS["action_result"]
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(data, schema, format_checker=None)


def test_d14_action_result_schema_validates_play_output(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    _core, env = live_core
    code, data, err = json_out(
        ["play", "--zone", "Zone One", "--search", "test title", "--type", "track", "--dry-run"], env
    )
    assert code == 0, err
    jsonschema.validate(data, SCHEMAS["action_result"], format_checker=None)


# -- D15 ---------------------------------------------------------------------


def test_d15_the_skill_has_no_dead_settings_search_example() -> None:
    skill = Path("src/roonctl/data/SKILL.md").read_text(encoding="utf-8")
    assert "settings Search" not in skill
    assert "input_prompt" in skill


def test_d15_readme_has_no_dead_settings_search_example() -> None:
    assert "settings Search" not in Path("README.md").read_text(encoding="utf-8")


def test_the_skill_tells_an_agent_not_to_start_playback() -> None:
    """The Safety section is the rule an agent reads before it touches a zone."""
    skill = Path("src/roonctl/data/SKILL.md").read_text(encoding="utf-8")
    assert "never starts audible playback without the user's explicit request" in skill


# -- the failure and format paths the fixes added ----------------------------

IMAGE_BYTES = b"\xff\xd8\xff\xe0fake-jpeg-bytes\xff\xd9"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"\x89PNG\r\n\x1a\nrest", "image/png"),
        (IMAGE_BYTES, "image/jpeg"),
        (b"GIF87arest", "image/gif"),
        (b"GIF89arest", "image/gif"),
        (b"BMrest", "image/bmp"),
        (b"RIFF\x00\x00\x00\x00WEBPrest", "image/webp"),
        (b"not an image", "application/octet-stream"),
    ],
)
def test_image_types_are_read_from_the_bytes(data: bytes, expected: str) -> None:
    assert sniff_image_type(data) == expected


def test_image_to_stdout_writes_the_bytes_and_warns(
    tmp_path: Path, live_core: tuple[FakeRoonCore, dict[str, str]]
) -> None:
    _core, env = live_core
    result = subprocess.run(
        [sys.executable, "-m", "roonctl", "image", "--key", "img-kob", "--image-format", "image/png", "--out", "-"],
        capture_output=True,
        env={**os.environ, **env, "NO_COLOR": "1"},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(b"\xff\xd8\xff")
    assert b"image/jpeg" in result.stderr


def test_loop_next_refuses_a_mode_it_cannot_advance(live_core: tuple[FakeRoonCore, dict[str, str]]) -> None:
    core, env = live_core
    core.zone("zone-living")["settings"]["loop"] = "shuffle"
    code, _out, err = json_out(["loop", "next", "--zone", "Zone One"], env)
    assert code == 7, err
    assert json.loads(err)["error"]["code"] == "loop_next_unsupported"


def test_play_all_whose_only_match_is_the_level_action_is_not_playable(
    stress: tuple[FakeRoonCore, dict[str, str]],
) -> None:
    _core, env = stress
    code, _out, err = json_out(
        [
            "play-all",
            "--zone",
            "Zone One",
            "Library",
            "Stress",
            "Albums",
            "Back To Black",
            "--match-title",
            "Play Album",
            "--dry-run",
        ],
        env,
    )
    assert code == 7, err
    assert json.loads(err)["error"]["code"] == "not_playable"


def test_a_registration_that_keeps_being_replaced_exits_3(tmp_path: Path) -> None:
    for core, env in _run_core(tmp_path, close_first_registrations=4):
        code, _out, err = json_out(["zones"], env)
        assert code == 3
        assert json.loads(err)["error"]["code"] == "connect_closed"
        assert core.registration_attempts == 4
