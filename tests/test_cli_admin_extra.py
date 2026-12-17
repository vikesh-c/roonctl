"""Admin edges: human views, auto-discovery, refusal paths and the config writes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import click

from roonctl import client as client_module
from roonctl import discovery as discovery_module
from roonctl.cli import admin
from roonctl.config import CoreConfig, ProfileConfig, Settings, save
from roonctl.discovery import Discovery
from roonctl.sood import CoreAnnouncement
from roonctl.tokens import TokenStore

from .fake_core import FakeRoonCore
from .helpers import json_out, run_cli


def _env(tmp_path: Path) -> dict[str, str]:
    return {"ROONCTL_CONFIG": str(tmp_path / "config.toml"), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}


def test_human_config_shows_defaults_cores_and_profiles(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save(
        Settings(
            path=path,
            default_core="main",
            default_profile="study",
            cores={
                "main": CoreConfig(name="main", host="10.0.0.5", port=9330),
                "attic": CoreConfig(name="attic", host="10.0.0.6", port=9330),
            },
            profiles={
                "study": ProfileConfig(name="study", core="main", zone="Desk", output="DAC"),
                "plain": ProfileConfig(name="plain"),
            },
        )
    )
    code, out, err = run_cli(["--human", "config", "show"], _env(tmp_path))
    assert code == 0, err
    assert "default:  core main" in out
    assert "default:  profile study" in out
    assert "cores:" in out
    assert "attic        10.0.0.6:9330" in out
    assert "profiles:" in out
    assert "study        core=main zone=Desk output=DAC" in out
    assert "plain        (no defaults)" in out


def test_human_discover_reports_a_moved_core() -> None:
    text = admin._human_discover({"updated": [{"name": "test", "new_host": "10.0.0.9"}]})
    assert "updated config: test to 10.0.0.9" in text


def test_pair_suppresses_a_duplicate_waiting_note(monkeypatch, plain_env: dict[str, str]) -> None:
    class FakeClient:
        session = SimpleNamespace(display_name="Test Core", to_dict=lambda: {"display_name": "Test Core"})

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_exc_info: object) -> None:
            self.close()

        def close(self) -> None:
            pass

    def fake_connect(*_args, **kwargs):
        note = SimpleNamespace(body={"message": "waiting for the Enable tap in Roon"})
        kwargs["on_waiting"](note)
        kwargs["on_waiting"](note)
        return FakeClient()

    monkeypatch.setattr(client_module.RoonClient, "connect", staticmethod(fake_connect))
    code, data, err = json_out(["pair", "--wait", "5"], plain_env)
    assert code == 0, err
    assert data["paired"] is True
    waits = [json.loads(line) for line in err.splitlines() if line.startswith("{")]
    # One note from the CLI itself, one from the callback: the duplicate was dropped.
    assert len(waits) == 2
    assert {event["message"] for event in waits} == {"waiting for the Enable tap in Roon"}


def test_pair_human_mode_tells_the_operator_where_to_tap(plain_env: dict[str, str]) -> None:
    code, _out, err = run_cli(["--human", "pair", "--wait", "5"], plain_env)
    assert code == 0, err
    assert "Settings > Extensions" in err


def test_status_reports_a_rejected_token(tmp_path: Path, unpaired_core: FakeRoonCore) -> None:
    config = tmp_path / "config.toml"
    save(
        Settings(
            path=config,
            cores={"test": CoreConfig(name="test", host=unpaired_core.host, port=unpaired_core.port)},
        )
    )
    TokenStore(tmp_path / "tokens.json").set("core-test-0001", "a-stale-token")
    code, data, err = json_out(["--timeout", "0.6", "status"], _env(tmp_path))
    assert code == 0, err
    assert data["authorized"] is False
    assert data["error"].startswith("auth_")


def test_status_reports_auto_discovery(tmp_path: Path, core: FakeRoonCore, monkeypatch) -> None:
    report = Discovery(
        cores=[
            CoreAnnouncement(
                host=core.host,
                port=core.port,
                display_name="Test Core",
                display_version="2.75",
                core_id="core-test-0001",
            )
        ],
        sources={},
        interfaces=[],
        tailscale_peers=["peer"],
        duration_ms=7,
        hosts_scanned=9,
    )
    monkeypatch.setattr(discovery_module, "probe", lambda _timeout: report)
    code, data, err = json_out(["status"], _env(tmp_path))
    assert code == 0, err
    assert data["auto_discovered"] is True
    assert data["discovery"]["hosts_scanned"] == 9
    assert data["discovery"]["tailscale_peers"] == 1


def test_config_init_dry_run_writes_nothing(tmp_path: Path) -> None:
    code, data, err = json_out(["--dry-run", "config", "init"], _env(tmp_path))
    assert code == 0, err
    assert data["created"] is True
    assert data["dry_run"] is True
    assert not (tmp_path / "config.toml").exists()


def test_config_core_add_default_is_honoured_in_the_dry_run(tmp_path: Path) -> None:
    code, data, err = json_out(
        ["--dry-run", "config", "core", "add", "main", "--host", "10.0.0.5", "--default"], _env(tmp_path)
    )
    assert code == 0, err
    assert data["core"]["name"] == "main"


def test_config_profile_remove_refuses_an_unknown_profile(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["config", "profile", "remove", "nope"], paired)
    assert code != 0
    assert json.loads(err)["error"]["code"] == "profile_not_found"


def test_config_profile_remove_clears_the_default(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save(
        Settings(
            path=path,
            default_profile="study",
            profiles={
                "study": ProfileConfig(name="study", zone="Desk"),
                "other": ProfileConfig(name="other"),
            },
        )
    )
    code, data, err = json_out(["config", "profile", "remove", "study"], _env(tmp_path))
    assert code == 0, err
    assert data["default_profile"] is None
    assert [profile["name"] for profile in data["profiles"]] == ["other"]


def test_param_rows_normalise_path_callable_and_tuple_defaults() -> None:
    assert admin._param_row(click.Option(["--path"], default=Path("/tmp/x")))["default"] == str(Path("/tmp/x"))
    assert admin._param_row(click.Option(["--fn"], default=lambda: 1))["default"] is None
    assert admin._param_row(click.Option(["--multi"], multiple=True, default=("a", "b")))["default"] == ["a", "b"]


def test_schema_unknown_command_is_a_not_found(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["schema", "--command", "nope"], paired)
    assert code != 0
    assert json.loads(err)["error"]["code"] == "command_not_found"
