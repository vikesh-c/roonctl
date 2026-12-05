"""Edges of the CLI state, config loading, filters, resolution and the skill installer."""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest

from roonctl import cli as cli_module
from roonctl import discovery as discovery_module
from roonctl.cli import State, emit, emit_error, emit_line, require_dry_run, zone_view
from roonctl.config import CoreConfig, Settings, load, replace_core
from roonctl.discovery import Discovery
from roonctl.errors import AmbiguousError, ConnectError, NotFoundError, UsageError
from roonctl.resolve import (
    ResolvedZone,
    describe_output,
    resolve_output,
    resolve_zone,
    zone_volume_percent,
)
from roonctl.schemas import schema_for
from roonctl.sood import CoreAnnouncement
from roonctl.tokens import TokenStore

from .helpers import run_cli


def _settings(tmp_path: Path, **kwargs: object) -> Settings:
    values: dict[str, object] = {"path": tmp_path / "config.toml"}
    values.update(kwargs)
    return Settings(**values)  # type: ignore[arg-type]


class _Client:
    def __init__(self, zones: list[dict] | None = None) -> None:
        self._zones = zones or []
        self.closed = False

    def zones(self) -> list[dict]:
        return self._zones

    def outputs(self) -> list[dict]:
        return []

    def close(self) -> None:
        self.closed = True


def test_subcommand_option_names_stop_at_a_double_dash() -> None:
    from roonctl.cli import _subcommand_option_names, app

    assert _subcommand_option_names(app, ["config", "--", "core"]) == set()


def test_hoist_keeps_an_equals_form_global_option_in_front() -> None:
    from roonctl.cli import hoist_global_options

    assert hoist_global_options(["--timeout=5", "zones"]) == ["--timeout=5", "zones"]
    assert hoist_global_options(["zones", "--timeout", "5"]) == ["--timeout", "5", "zones"]
    assert hoist_global_options(["config", "core", "add", "--host", "x"], local={"--host"}) == [
        "config",
        "core",
        "add",
        "--host",
        "x",
    ]


def test_core_config_reraises_a_usage_error_it_did_not_expect(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    monkeypatch.setattr(Settings, "resolve_core", lambda *_a, **_k: (_ for _ in ()).throw(UsageError("bad", code="x")))
    with pytest.raises(UsageError, match="bad"):
        State(settings=settings).core_config()


def test_core_config_auto_discovers_on_first_run(tmp_path: Path, monkeypatch, capsys) -> None:
    settings = _settings(tmp_path, cores={})
    found = CoreConfig(name="found", host="10.0.0.7", port=9330)
    report = Discovery(cores=[], sources={}, interfaces=[], tailscale_peers=[], duration_ms=1, hosts_scanned=0)
    monkeypatch.setattr(
        Settings, "resolve_core", lambda *_a, **_k: (_ for _ in ()).throw(UsageError("none", code="core_required"))
    )
    monkeypatch.setattr(discovery_module, "auto_configure", lambda *_a, **_k: (found, settings, report))
    state = State(settings=settings, verbose=True)
    assert state.core_config() is found
    assert "discovered found at 10.0.0.7:9330" in capsys.readouterr().err
    assert state.discovery is report


def test_client_verbose_logs_the_connection(tmp_path: Path, monkeypatch, capsys) -> None:
    client = _Client()
    settings = _settings(tmp_path, cores={"test": CoreConfig(name="test", host="127.0.0.1", port=9330)})
    monkeypatch.setattr(cli_module.RoonClient, "connect", staticmethod(lambda *_a, **_k: client))
    state = State(settings=settings, verbose=True)
    assert state.client() is client
    assert state.client() is client
    assert "connecting to 127.0.0.1:9330" in capsys.readouterr().err


def test_client_reraises_a_connect_error_when_the_address_was_pinned(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path, cores={"test": CoreConfig(name="test", host="127.0.0.1", port=9330, unique_id="u1")})
    TokenStore(settings.tokens_path).set("u1", "token")
    monkeypatch.setattr(
        cli_module.RoonClient, "connect", staticmethod(lambda *_a, **_k: (_ for _ in ()).throw(ConnectError("down")))
    )
    with pytest.raises(ConnectError, match="down"):
        State(settings=settings, host="10.0.0.1").client()


def test_client_finds_a_core_that_moved_and_rebinds_it(tmp_path: Path, monkeypatch, capsys) -> None:
    settings = _settings(tmp_path, cores={"test": CoreConfig(name="test", host="127.0.0.1", port=9330, unique_id="u1")})
    TokenStore(settings.tokens_path).set("u1", "token")
    client = _Client()
    calls = {"n": 0}

    def connect(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectError("down")
        return client

    moved = CoreAnnouncement(host="10.0.0.9", port=9330, display_name="Core", display_version="2.75", unique_id="u1")
    monkeypatch.setattr(cli_module.RoonClient, "connect", staticmethod(connect))
    monkeypatch.setattr(discovery_module, "probe_core", lambda *_a, **_k: {"core_id": "u1"})
    monkeypatch.setattr(
        discovery_module,
        "probe",
        lambda **_k: Discovery(
            cores=[moved], sources={}, interfaces=[], tailscale_peers=[], duration_ms=1, hosts_scanned=0
        ),
    )
    state = State(settings=settings, verbose=True)
    assert state.client() is client
    assert state.settings.cores["test"].host == "10.0.0.9"
    assert state.discovery is not None
    assert "moved to 10.0.0.9:9330" in capsys.readouterr().err


def test_client_refuses_to_rebind_a_core_with_the_wrong_id(tmp_path: Path, monkeypatch) -> None:
    # Regression for H-1: a discovery reply that claims the configured unique id must
    # not move the address unless the host proves the same id over TCP.
    settings = _settings(tmp_path, cores={"test": CoreConfig(name="test", host="127.0.0.1", port=9330, unique_id="u1")})
    TokenStore(settings.tokens_path).set("u1", "token")
    calls = {"connect": 0}

    def connect(*_args, **_kwargs):
        calls["connect"] += 1
        if calls["connect"] == 1:
            raise ConnectError("down")
        return _Client()

    moved = CoreAnnouncement(host="10.0.0.9", port=9330, display_name="Core", unique_id="u1")
    monkeypatch.setattr(cli_module.RoonClient, "connect", staticmethod(connect))
    monkeypatch.setattr(discovery_module, "probe_core", lambda *_a, **_k: {"core_id": "someone-else"})
    monkeypatch.setattr(
        discovery_module,
        "probe",
        lambda **_k: Discovery(
            cores=[moved], sources={}, interfaces=[], tailscale_peers=[], duration_ms=1, hosts_scanned=0
        ),
    )
    with pytest.raises(ConnectError) as excinfo:
        State(settings=settings).client()
    assert excinfo.value.code == "core_mismatch"
    assert calls["connect"] == 1
    assert not settings.path.exists()


def test_client_raises_when_the_moved_core_is_not_found(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path, cores={"test": CoreConfig(name="test", host="127.0.0.1", port=9330, unique_id="u1")})
    TokenStore(settings.tokens_path).set("u1", "token")
    monkeypatch.setattr(
        cli_module.RoonClient, "connect", staticmethod(lambda *_a, **_k: (_ for _ in ()).throw(ConnectError("down")))
    )
    monkeypatch.setattr(
        discovery_module,
        "probe",
        lambda **_k: Discovery(cores=[], sources={}, interfaces=[], tailscale_peers=[], duration_ms=1, hosts_scanned=0),
    )
    with pytest.raises(ConnectError, match="down"):
        State(settings=settings).client()


def test_optional_zone_uses_the_env_or_a_single_zone(tmp_path: Path, monkeypatch) -> None:
    zones = [{"zone_id": "z1", "display_name": "One"}]
    state = State(settings=_settings(tmp_path))
    assert state.optional_zone(_Client(zones)) == ResolvedZone(zones[0], "only_zone")
    monkeypatch.setenv("ROONCTL_ZONE", "One")
    chosen = state.optional_zone(_Client(zones))
    assert chosen is not None and chosen.matched_by == "exact"
    monkeypatch.delenv("ROONCTL_ZONE")
    assert State(settings=_settings(tmp_path)).optional_zone(_Client()) is None


def test_emit_variants(capsys) -> None:
    state = State(settings=Settings(path=Path("/tmp/roonctl-test.toml")), json_mode=False)
    emit(state, {"a": 1}, "plain text")
    emit(state, {"a": 1})
    emit(state, {}, lambda data: f"callable {data}")
    emit_line({"b": 2})
    emit_error(UsageError("bad", hint="try again"), json_mode=False)
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert lines[0] == "plain text"
    assert '"a": 1' in captured.out
    assert any(line.startswith("callable") for line in lines)
    assert json.loads(next(line for line in lines if line.startswith('{"b"'))) == {"b": 2}
    assert "roonctl: usage: bad" in captured.err and "hint: try again" in captured.err


def test_emit_strips_control_characters_from_human_output_only(capsys) -> None:
    state = State(settings=Settings(path=Path("/tmp/roonctl-test.toml")), json_mode=False)
    emit(state, {"name": "\x1b[31mred"}, "\x1b[2Jhuman")
    emit(state, {"name": "\x1b[31mred"})
    captured = capsys.readouterr()
    assert "\x1b" not in captured.out
    assert "\ufffd[2Jhuman" in captured.out
    # JSON is data for machines: the value stays intact, escaped by json.dumps.
    assert '"name": "\\u001b[31mred"' in captured.out


def test_emit_error_json(capsys) -> None:
    emit_error(NotFoundError("core_not_found", "no core"), json_mode=True)
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "core_not_found"


def test_zone_view_omits_volume_percent_without_a_volume() -> None:
    zone = {"zone_id": "z1", "display_name": "One", "outputs": [{"output_id": "o1", "display_name": "Amp"}]}
    view = zone_view(zone, [{"output_id": "o1", "zone_id": "z1", "display_name": "Amp"}])
    assert view["outputs"] == [{"output_id": "o1", "zone_id": "z1", "display_name": "Amp"}]


def test_require_dry_run_only_echoes_in_dry_run(capsys) -> None:
    require_dry_run(State(settings=Settings(path=Path("/tmp/x.toml"))), {"a": 1})
    assert capsys.readouterr().out == ""
    require_dry_run(State(settings=Settings(path=Path("/tmp/x.toml")), dry_run=True), {"a": 1})
    assert json.loads(capsys.readouterr().out) == {"a": 1}


def test_timeout_environment_is_validated(tmp_path: Path) -> None:
    env = {"ROONCTL_CONFIG": str(tmp_path / "config.toml"), "ROONCTL_TIMEOUT": "soon"}
    code, _data, err = run_cli(["zones"], env)
    assert code == 2 and "not a number" in err
    env["ROONCTL_TIMEOUT"] = "-1"
    code, _data, err = run_cli(["zones"], env)
    assert code == 2 and "must be positive" in err


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (click.exceptions.Exit(7), 7),
        (click.UsageError("bad usage"), 2),
        (click.ClickException("bad"), 2),
        (UsageError("bad"), 2),
        (BrokenPipeError(), 0),
        (KeyboardInterrupt(), 130),
        (ValueError("boom"), 1),
    ],
)
def test_run_maps_every_failure_to_an_exit_code(monkeypatch, capsys, raised: BaseException, expected: int) -> None:
    def fail(*_args, **_kwargs):
        raise raised

    monkeypatch.setattr(cli_module.app, "main", fail)
    monkeypatch.setattr("sys.argv", ["roonctl", "--verbose", "zones"])
    with pytest.raises(SystemExit) as exit_info:
        cli_module.run()
    assert exit_info.value.code == expected
    capsys.readouterr()


def test_profile_missing_is_a_not_found(tmp_path: Path) -> None:
    with pytest.raises(NotFoundError, match="no profile named"):
        _settings(tmp_path, profiles={}).profile("evening")


def test_resolve_core_handles_env_and_overrides(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path, cores={"one": CoreConfig(name="one", host="h", port=9330)})
    assert settings.resolve_core().name == "one"
    assert settings.resolve_core(host="example").name == "cli"
    monkeypatch.setenv("ROONCTL_PORT", "9331")
    assert settings.resolve_core(host="example").port == 9331
    monkeypatch.setenv("ROONCTL_PORT", "soon")
    with pytest.raises(UsageError, match="ROONCTL_PORT"):
        settings.resolve_core(host="example")
    monkeypatch.delenv("ROONCTL_PORT")
    with pytest.raises(UsageError, match="port out of range"):
        settings.resolve_core(port=0)
    with pytest.raises(NotFoundError, match="no Core named"):
        settings.resolve_core("missing")
    with pytest.raises(UsageError, match="no Roon Core selected") as info:
        _settings(tmp_path).resolve_core()
    assert info.value.code == "core_required"


def _write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "bad.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("default_core = 'x'\n", "default_core names unknown Core"),
        ("timeout = 0\n", "timeout must be a positive number"),
        ("nope = 1\n", "unknown key"),
        ("[core.a]\nport = 9330\n", "needs a non-empty host"),
        ("[core.a]\nhost = 'h'\nport = 0\n", "port must be an integer"),
        ("[core.a]\nhost = 'h'\nunique_id = ''\n", "unique_id must be a non-empty string"),
        ("[profile.p]\ncore = 'missing'\n", "names unknown Core"),
        ("[profile.p]\nvolume_step = 0\n", "volume_step must be a positive integer"),
        ("[core]\na = 1\n", "TOML table"),
        ("[profile]\np = 1\n", "TOML table"),
    ],
)
def test_config_load_rejects_bad_values(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(UsageError, match=message):
        load(_write_config(tmp_path, text))


def test_config_load_rejects_a_missing_profile_default(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="default_profile names unknown profile"):
        load(_write_config(tmp_path, "default_profile = 'p'\n"))


def test_config_load_rejects_a_bad_toml_file(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="cannot read"):
        load(_write_config(tmp_path, "not = [toml"))


def test_replace_core_keeps_an_explicit_default(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        default_core="one",
        cores={"one": CoreConfig(name="one", host="h", port=9330)},
    )
    updated = replace_core(settings, CoreConfig(name="two", host="h", port=9330))
    assert updated.default_core == "one"
    assert set(updated.cores) == {"one", "two"}


def test_filter_options_reject_incomplete_field_patterns() -> None:
    from roonctl.cli.filteropts import build_item_filter

    with pytest.raises(UsageError, match="FIELD=TEXT"):
        build_item_filter(match_field=("oops",))
    with pytest.raises(UsageError, match="cannot be empty"):
        build_item_filter(match_any=("",))


def test_resolve_zone_edge_cases() -> None:
    duplicate = [
        {"zone_id": "z1", "display_name": "Same"},
        {"zone_id": "z2", "display_name": "Same"},
    ]
    with pytest.raises(AmbiguousError, match="more than one zone") as info:
        resolve_zone(duplicate, "Same")
    assert info.value.code == "ambiguous_zone"
    with pytest.raises(UsageError, match="empty zone"):
        resolve_zone(duplicate, " ")
    zones = [{"zone_id": "z1", "display_name": "Living", "outputs": [{"output_id": "o1", "display_name": "Amp"}]}]
    assert resolve_zone(zones, "o1").matched_by == "output_id"
    assert resolve_zone(zones, "Amp").matched_by == "output_name"
    with pytest.raises(NotFoundError, match="no zone matches"):
        resolve_zone(zones, "Kitchen")


def test_resolve_output_edges() -> None:
    outputs = [{"output_id": "o1", "display_name": "Amp", "zone_id": "z1"}]
    with pytest.raises(NotFoundError, match="no output matches"):
        resolve_output(outputs, "Amp", zone={"zone_id": "z2"})
    assert resolve_output(outputs, "Amp", zone={"zone_id": "z1"})[1] == "exact"
    assert describe_output(outputs[0])["display_name"] == "Amp"


def test_zone_volume_percent_reports_the_first_capable_output() -> None:
    zone = {"zone_id": "z1", "outputs": [{"output_id": "o1", "display_name": "Amp"}]}
    outputs = [
        {
            "output_id": "o1",
            "zone_id": "z1",
            "display_name": "Amp",
            "volume": {"type": "number", "min": 0, "max": 100, "value": 25},
        }
    ]
    assert zone_volume_percent(zone, outputs) == 25
    assert zone_volume_percent(zone, [{"output_id": "o1", "zone_id": "z1", "display_name": "Amp"}]) is None


def test_schema_for_unknown_name_is_a_key_error() -> None:
    with pytest.raises(KeyError, match="known:"):
        schema_for("nope")


def test_skill_renderers_reject_a_broken_bundle(monkeypatch) -> None:
    from roonctl.cli import skillcmd

    monkeypatch.setattr(skillcmd, "skill_text", lambda: "no frontmatter")
    with pytest.raises(UsageError, match="no frontmatter"):
        skillcmd._split("no frontmatter")
    monkeypatch.setattr(skillcmd, "skill_text", lambda: "---\nv: 1\n---\n<!-- roonctl-skill-version: 9.9.9 -->\n")
    with pytest.raises(UsageError, match="stamp does not match"):
        skillcmd.render_skill()


def test_skill_resolve_target_relative_path(tmp_path: Path, monkeypatch) -> None:
    from roonctl.cli import skillcmd

    monkeypatch.chdir(tmp_path)
    target = skillcmd.resolve_target("./notes")
    assert target.path == tmp_path / "notes" / "SKILL.md"
    assert skillcmd.resolve_target(str(tmp_path / "AGENTS.md")).kind == "block"
    with pytest.raises(UsageError, match="unknown target"):
        skillcmd.resolve_target("hermez")


def test_skill_read_reports_permission_errors(tmp_path: Path, monkeypatch) -> None:
    from roonctl.cli import skillcmd

    path = tmp_path / "secret.md"
    path.write_text("x", encoding="utf-8")
    real_open = open

    def deny(file: object, *args: object, **kwargs: object) -> object:
        if Path(file) == path:  # type: ignore[arg-type]
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(file, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("builtins.open", deny)
    with pytest.raises(UsageError, match=r"cannot read|not valid"):
        skillcmd._read(path)


def test_skill_block_span_rejects_damaged_markers() -> None:
    from roonctl.cli import skillcmd

    with pytest.raises(UsageError, match="out of order"):
        skillcmd._block_span(f"{skillcmd.END}\n{skillcmd.BEGIN}\n")
    with pytest.raises(UsageError, match="markers"):
        skillcmd._block_span(f"{skillcmd.BEGIN}\n{skillcmd.BEGIN}\n")


def test_skill_inspect_reads_blocks_and_foreign_stamps(tmp_path: Path) -> None:
    from roonctl.cli import skillcmd

    block = tmp_path / "AGENTS.md"
    block.write_text(f"intro\n{skillcmd.render_block()}\n", encoding="utf-8")
    assert skillcmd.inspect(skillcmd.Target("agents", "block", block)).status == "up-to-date"
    block.write_text(f"intro\n{skillcmd.BEGIN}\nold\n{skillcmd.END}\n", encoding="utf-8")
    assert skillcmd.inspect(skillcmd.Target("agents", "block", block)).status == "outdated"
    assert skillcmd.inspect(skillcmd.Target("agents", "block", tmp_path / "absent.md")).status == "absent"
    foreign = tmp_path / "SKILL.md"
    foreign.write_text("someone else's", encoding="utf-8")
    assert skillcmd.inspect(skillcmd.Target("x", "skill", foreign)).status == "foreign"


def test_skill_atomic_write_cleans_up_on_failure(tmp_path: Path, monkeypatch) -> None:
    from roonctl.cli import skillcmd

    target = tmp_path / "SKILL.md"

    def refuse(*_args, **_kwargs):
        raise OSError(13, "denied")

    monkeypatch.setattr(skillcmd.os, "replace", refuse)
    with pytest.raises(UsageError, match="cannot write"):
        skillcmd.install_one(skillcmd.Target("x", "skill", target), force=False)
    assert not list(tmp_path.glob(".roonctl-skill-*"))


def test_skill_commands_render_human_views(paired: dict[str, str], tmp_path: Path) -> None:
    code, out, err = run_cli(["--human", "skill", "show"], paired)
    assert code == 0, err
    assert "roonctl" in out
    code, out, err = run_cli(["--human", "skill", "targets"], {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)})
    assert code == 0, err
    assert "TARGET" in out and "docs checked" in out


def test_skill_install_reports_every_failed_target(tmp_path: Path) -> None:
    first, second = tmp_path / "one" / "SKILL.md", tmp_path / "two" / "SKILL.md"
    for path in (first, second):
        path.parent.mkdir(parents=True)
        path.write_text("foreign", encoding="utf-8")
    code, _out, err = run_cli(
        ["skill", "install", "--target", str(first), "--target", str(second)], {"HOME": str(tmp_path)}
    )
    assert code == 2
    payload = json.loads(err)
    assert payload["error"]["code"] == "skill_install_failed"
    assert str(first) in payload["error"]["message"] and str(second) in payload["error"]["message"]
