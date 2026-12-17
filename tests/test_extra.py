"""Remaining edges: discovery UI, config errors, volume unsupported paths, CLI plumbing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from roonctl import __version__
from roonctl.cli import _json_mode_for_parse_failure, hoist_global_options
from roonctl.config import CoreConfig, Settings
from roonctl.errors import AmbiguousError, NotFoundError, UnsupportedError, UsageError
from roonctl.resolve import default_zone, match_one, outputs_for_zone
from roonctl.sood import CoreAnnouncement
from roonctl.tokens import TokenStore
from roonctl.volume import (
    percent_to_raw,
    plan_absolute,
    plan_raw,
    plan_relative,
    plan_step,
    raw_to_percent,
    relative_raw,
)

from .fake_core import TOKEN
from .helpers import json_out, run_cli


def test_discover_command_renders_and_json(paired: dict[str, str], monkeypatch) -> None:
    from roonctl import discovery as discovery_module
    from roonctl.discovery import Discovery

    cores = [
        CoreAnnouncement(
            host="10.0.0.5",
            port=9330,
            display_name="Core",
            display_version="2.75",
            http_port=9100,
        )
    ]
    report = Discovery(
        cores=cores,
        sources={"10.0.0.5:9330": ["multicast/broadcast"]},
        interfaces=[],
        tailscale_peers=[],
        duration_ms=5,
        hosts_scanned=0,
    )
    monkeypatch.setattr(discovery_module, "probe", lambda _wait, **_kwargs: report)
    code, data, err = json_out(["discover", "--wait", "0.2"], paired)
    assert code == 0, err
    assert data["count"] == 1
    assert data["cores"][0]["host"] == "10.0.0.5"
    assert data["cores"][0]["source"] == ["multicast/broadcast"]

    code, out, err = run_cli(["--human", "discover", "--wait", "0.2"], paired)
    assert code == 0, err
    assert "Core" in out and "10.0.0.5" in out


def test_status_human_view(paired: dict[str, str]) -> None:
    code, out, err = run_cli(["--human", "status"], paired)
    assert code == 0, err
    assert "authorized: yes" in out
    assert "zones:     2" in out


def test_config_errors_are_explicit(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    env = {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    assert json_out(["config", "init"], env)[0] == 0
    assert json_out(["config", "init"], env)[1]["created"] is False

    code, _out, err = run_cli(["config", "core", "use", "missing"], env)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "core_not_found"

    code, _out, err = run_cli(["config", "profile", "add", "p", "--core", "missing"], env)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "core_not_found"

    code, _out, err = run_cli(["config", "core", "remove", "missing"], env)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "core_not_found"

    code, _out, err = run_cli(["config", "profile", "use", "missing"], env)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "profile_not_found"


def test_config_show_without_a_file(tmp_path: Path) -> None:
    env = {"ROONCTL_CONFIG": str(tmp_path / "missing" / "config.toml"), "ROONCTL_TOKENS": str(tmp_path / "t.json")}
    code, data, err = json_out(["config", "show"], env)
    assert code == 0, err
    assert data["cores"] == []
    assert data["default_core"] is None


def test_schema_with_no_argument_lists_names(paired: dict[str, str]) -> None:
    code, data, err = json_out(["schema"], paired)
    assert code == 0, err
    assert "zone_list" in data["schemas"]
    assert data["schemas"] == sorted(data["schemas"])


def test_volume_unsupported_paths() -> None:
    with pytest.raises(UnsupportedError):
        percent_to_raw({"type": "incremental"}, 50)
    with pytest.raises(UnsupportedError):
        relative_raw({"type": "incremental"}, 5)
    with pytest.raises(UnsupportedError):
        plan_absolute({"output_id": "o"}, 50)
    with pytest.raises(UnsupportedError):
        plan_relative({"output_id": "o"}, 5)
    with pytest.raises(UnsupportedError):
        plan_step({"output_id": "o"}, 1)
    with pytest.raises(UnsupportedError):
        plan_raw({"output_id": "o"}, 1)


def test_plan_raw_clamps_and_reports() -> None:
    output = {"output_id": "o", "volume": {"type": "db", "min": -80, "max": 0, "value": -40, "step": 1}}
    plan = plan_raw(output, 10)
    assert plan.value == 0
    assert plan.target_percent == 100
    low = plan_raw(output, -200)
    assert low.value == -80
    assert low.target_percent == 0


def test_volume_zero_span_and_no_step() -> None:
    assert raw_to_percent({"min": 5, "max": 5, "value": 5}) == 0
    assert raw_to_percent({"min": 5, "max": 5, "value": 6}) == 100
    assert percent_to_raw({"min": 0, "max": 100, "value": 0}, 42) == 42


def test_relative_raw_negative_rounding() -> None:
    volume = {"type": "number", "min": 0, "max": 100, "value": 50, "step": 2}
    assert relative_raw(volume, -1) == -2


def test_token_store_rejects_corruption(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    path.write_text("{not json")
    with pytest.raises(UsageError) as excinfo:
        TokenStore(path).get("x")
    assert excinfo.value.code == "token_file_invalid"

    path.write_text('{"no_tokens": true}')
    with pytest.raises(UsageError):
        TokenStore(path).ids()


def test_token_store_remove(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.set("a", TOKEN)
    assert store.ids() == ["a"]
    removed = store.remove("a")
    assert removed is True
    removed_again = store.remove("a")
    assert removed_again is False


def test_match_one_exact_prefix_and_substring() -> None:
    candidates = [{"name": "Zone One"}, {"name": "Zone One Upstairs"}, {"name": "Office"}]
    options = {"key": lambda item: item["name"], "kind": "zone", "describe": lambda item: item}
    found, matched_by = match_one("office", candidates, **options)
    assert found["name"] == "Office" and matched_by == "exact"
    found, matched_by = match_one("Upstairs", candidates, **options)
    assert found["name"] == "Zone One Upstairs" and matched_by == "contains"
    with pytest.raises(AmbiguousError):
        match_one("Z", candidates, **options)
    with pytest.raises(NotFoundError):
        match_one("nowhere", candidates, **options)


def test_default_zone_and_outputs_for_zone() -> None:
    zones = [
        {"zone_id": "z1", "display_name": "One", "outputs": [{"output_id": "o1", "display_name": "Amp"}]},
        {"zone_id": "z2", "display_name": "Two", "outputs": [{"output_id": "o2", "display_name": "Amp Two"}]},
    ]
    assert default_zone(zones[:1], None, None).zone_id == "z1"
    with pytest.raises(UsageError):
        default_zone(zones, None, None)
    assert default_zone(zones, "two", None).zone_id == "z2"
    assert outputs_for_zone(zones[0], [{"output_id": "o1", "zone_id": "z1", "display_name": "Amp"}]) == [
        {"output_id": "o1", "zone_id": "z1", "display_name": "Amp"}
    ]
    with pytest.raises(NotFoundError):
        default_zone([], None, None)


def test_hoist_helper_protects_subcommand_options() -> None:
    args = ["config", "core", "add", "main", "--host", "10.0.0.5", "--json"]
    hoisted = hoist_global_options(args, local={"--host"})
    assert hoisted[0] == "--json"
    assert hoisted[-2:] == ["--host", "10.0.0.5"]

    assert hoist_global_options(["zones", "--", "--json"], local=set()) == ["zones", "--", "--json"]
    assert hoist_global_options(["-V"], local=set()) == ["-V"]


def test_json_mode_for_parse_failure(monkeypatch) -> None:
    monkeypatch.delenv("ROONCTL_JSON", raising=False)
    assert _json_mode_for_parse_failure(["--json"]) is True
    assert _json_mode_for_parse_failure(["--human"]) is False
    monkeypatch.setenv("ROONCTL_JSON", "on")
    assert _json_mode_for_parse_failure([]) is True
    monkeypatch.setenv("ROONCTL_JSON", "off")
    assert _json_mode_for_parse_failure([]) is False


def test_cli_without_a_command_prints_help(plain_env: dict[str, str]) -> None:
    code, out, _err = run_cli([], plain_env)
    assert code == 0
    assert "Usage:" in out


def test_cli_version(plain_env: dict[str, str]) -> None:
    code, out, _err = run_cli(["--version"], plain_env)
    assert code == 0
    assert __version__ in out


def test_unknown_command_is_a_usage_error(plain_env: dict[str, str]) -> None:
    code, _out, err = run_cli(["nonsense"], plain_env)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "usage"


def test_missing_zone_is_not_found(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["zones", "--zone", "Nowhere"], paired)
    assert code == 5
    payload = json.loads(err)
    assert payload["error"]["code"] == "zone_not_found"


def test_ambiguous_zone(paired: dict[str, str], core) -> None:
    core.zones.append(
        {
            "zone_id": "zone-living-2",
            "display_name": "Zone One Upstairs",
            "state": "stopped",
            "outputs": [],
        }
    )
    code, _out, err = run_cli(["zones", "--zone", "one"], paired)
    assert code == 6
    payload = json.loads(err)
    assert payload["error"]["code"] == "ambiguous_zone"
    assert len(payload["error"]["details"]["candidates"]) == 2


def test_not_found_helper() -> None:
    assert NotFoundError("x", "y").code == "x"


def test_config_env_core_name(tmp_path: Path, core) -> None:
    config = tmp_path / "config.toml"
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set("core-test-0001", TOKEN)
    settings = Settings(
        path=config, default_core="test", cores={"test": CoreConfig(name="test", host=core.host, port=core.port)}
    )
    from roonctl.config import save

    save(settings)
    env = {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tokens.path), "ROONCTL_CORE": "test"}
    code, data, err = json_out(["zones"], env)
    assert code == 0, err
    assert len(data) == 2
