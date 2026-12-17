"""Setup, introspection, pairing and the portable skill."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from roonctl import __version__
from roonctl.cli import skillcmd
from roonctl.config import CoreConfig, Settings, load, save
from roonctl.errors import UsageError
from roonctl.spec import COMMANDS
from roonctl.tokens import TokenStore

from .fake_core import TOKEN, FakeRoonCore
from .helpers import json_out, run_cli


def test_pair_stores_token_but_never_prints_it(tmp_path: Path, plain_env: dict[str, str], core: FakeRoonCore) -> None:
    code, data, err = json_out(["pair", "--wait", "5"], plain_env)
    assert code == 0, err
    assert data["paired"] is True
    assert data["core"]["display_name"] == "Test Core"
    assert TOKEN not in json.dumps(data)
    stored = TokenStore(Path(plain_env["ROONCTL_TOKENS"]))
    assert stored.get("core-test-0001") == TOKEN
    token_path = Path(plain_env["ROONCTL_TOKENS"])
    if os.name == "nt":
        # Windows has no mode bits; the profile ACL is the protection.
        assert stored.audit()["secure"] is True
        assert stored.audit()["mode"] is None
    else:
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o600


def test_pair_reports_already_paired(paired: dict[str, str]) -> None:
    code, data, _err = json_out(["pair", "--wait", "5"], paired)
    assert code == 0
    assert data["event"] == "already_paired"


def test_pair_announces_waiting_on_stderr_for_agents(
    tmp_path: Path, plain_env: dict[str, str], core: FakeRoonCore
) -> None:
    code, data, err = json_out(["pair", "--wait", "5"], plain_env)
    assert code == 0, err
    events = [json.loads(line) for line in err.splitlines() if line.startswith("{")]
    assert events[0]["event"] == "waiting"
    assert data["paired"] is True


def test_status_when_authorized(paired: dict[str, str]) -> None:
    code, data, err = json_out(["status"], paired)
    assert code == 0, err
    assert data["authorized"] is True
    assert data["zones"] == 2
    assert data["outputs"] == 2
    assert data["error"] is None
    assert data["tokens"]["secure"] is True


def test_status_when_the_token_is_missing(plain_env: dict[str, str]) -> None:
    code, data, err = json_out(["status"], plain_env)
    assert code == 0, err
    assert data["authorized"] is False
    assert data["error"].startswith("auth_required")


def test_zones_without_a_token_fails_with_auth_exit_code(tmp_path: Path, unpaired_core: FakeRoonCore) -> None:
    config = tmp_path / "config.toml"
    save(
        Settings(path=config, cores={"test": CoreConfig(name="test", host=unpaired_core.host, port=unpaired_core.port)})
    )
    env = {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, _out, err = run_cli(["--timeout", "1", "zones"], env)
    assert code == 4
    assert json.loads(err)["error"]["code"] == "auth_timeout"


def test_pair_timeout_tells_the_user_to_run_pair_again(tmp_path: Path, unpaired_core: FakeRoonCore) -> None:
    config = tmp_path / "config.toml"
    save(
        Settings(path=config, cores={"test": CoreConfig(name="test", host=unpaired_core.host, port=unpaired_core.port)})
    )
    env = {
        "ROONCTL_CONFIG": str(config),
        "ROONCTL_TOKENS": str(tmp_path / "tokens.json"),
        "ROONCTL_JSON": "0",
    }
    # The one test that waits out a real timeout: --wait cannot go below 5 seconds.
    code, out, err = run_cli(["pair", "--wait", "5"], env)
    assert code == 4
    assert out == ""
    assert "In Roon: Settings > Extensions > roonctl > Enable" in err
    assert "pairing timed out after 5 seconds" in err
    assert "run `roonctl pair` again" in err
    assert "--wait" in err


def test_config_lifecycle(tmp_path: Path) -> None:
    config = tmp_path / "nested" / "config.toml"
    env = {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}

    code, data, err = json_out(["config", "init"], env)
    assert code == 0, err
    assert data["created"] is True
    assert config.exists()

    code, data, err = json_out(["config", "core", "add", "main", "--host", "10.0.0.5", "--port", "9331"], env)
    assert code == 0, err
    assert any(core["name"] == "main" for core in data["cores"])

    code, data, err = json_out(["config", "core", "use", "main"], env)
    assert code == 0, err
    assert data["default_core"] == "main"

    code, data, err = json_out(["config", "profile", "add", "study", "--core", "main", "--zone", "Desk"], env)
    assert code == 0, err
    assert any(profile["name"] == "study" for profile in data["profiles"])

    code, data, err = json_out(["config", "profile", "use", "study"], env)
    assert code == 0, err
    assert data["default_profile"] == "study"

    code, data, err = json_out(["config", "core", "remove", "main"], env)
    assert code == 0, err
    assert not any(core["name"] == "main" for core in data["cores"])


def test_pair_dry_run_registers_nothing(plain_env: dict[str, str]) -> None:
    code, data, err = json_out(["--dry-run", "pair", "--wait", "5"], plain_env)
    assert code == 0, err
    assert data["event"] == "would_pair"
    assert data["paired"] is False
    assert not Path(plain_env["ROONCTL_TOKENS"]).exists()


def test_config_quotes_a_core_name_with_a_space(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    env = {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, _data, err = json_out(["config", "core", "add", "my core", "--host", "1.2.3.4"], env)
    assert code == 0, err
    code, data, err = json_out(["config", "core", "list"], env)
    assert code == 0, err
    assert [core["name"] for core in data["cores"]] == ["my core"]


def test_config_show_never_contains_a_token(paired: dict[str, str]) -> None:
    code, data, err = json_out(["config", "show"], paired)
    assert code == 0, err
    assert TOKEN not in json.dumps(data)
    assert data["tokens"]["secure"] is True
    assert data["tokens"]["exists"] is True


def test_config_dry_run_does_not_write(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    env = {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, data, err = json_out(["--dry-run", "config", "core", "add", "x", "--host", "1.2.3.4"], env)
    assert code == 0, err
    assert data["dry_run"] is True
    assert not config.exists()


def test_commands_cover_the_click_tree(paired: dict[str, str]) -> None:
    code, data, err = json_out(["commands"], paired)
    assert code == 0, err
    rows = {row["path"]: row for row in data["commands"]}
    assert set(COMMANDS).issubset(rows)
    for path, spec in COMMANDS.items():
        assert rows[path]["summary"] == spec.summary
        assert rows[path]["changes_state"] is spec.changes_state
        assert rows[path]["dry_run"] is spec.dry_run
        assert rows[path]["output"] == spec.output
    assert {entry["name"] for entry in data["exit_codes"]} >= {
        "ok",
        "usage",
        "connect",
        "auth",
        "not_found",
        "ambiguous",
        "unsupported",
        "timeout",
        "refused",
        "protocol",
    }
    assert "zone" in data["schemas"]


def test_every_state_changing_command_advertises_dry_run(paired: dict[str, str]) -> None:
    code, data, err = json_out(["commands"], paired)
    assert code == 0, err
    missing = [row["path"] for row in data["commands"] if row["changes_state"] and not row["dry_run"]]
    assert missing == []


def test_commands_reports_parameters(paired: dict[str, str]) -> None:
    code, data, err = json_out(["commands"], paired)
    assert code == 0, err
    volume = next(row for row in data["commands"] if row["path"] == "volume")
    names = {param["name"] for param in volume["params"]}
    assert {"absolute_percent", "relative_percent", "output_name"} <= names
    assert volume["changes_state"] is True
    assert volume["dry_run"] is True


def test_schema_by_command_and_name(paired: dict[str, str]) -> None:
    code, data, err = json_out(["schema", "--command", "zones"], paired)
    assert code == 0, err
    assert data["name"] == "zone_list"
    assert data["schema"]["type"] == "array"

    code, data, err = json_out(["schema", "zone_list"], paired)
    assert code == 0, err
    assert data["schema"]["items"]["properties"]["zone_id"]["type"] == "string"


def test_zone_schema_knows_every_loop_mode_the_cli_accepts(paired: dict[str, str]) -> None:
    code, data, err = json_out(["schema", "zone"], paired)
    assert code == 0, err
    loop = data["schema"]["properties"]["settings"]["properties"]["loop"]
    assert set(loop["enum"]) >= {"disabled", "loop", "loop_one", "next"}


def test_schema_unknown_name_is_a_not_found(paired: dict[str, str]) -> None:
    code, _out, err = run_cli(["schema", "nope"], paired)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "schema_not_found"


def test_skill_show_is_stamped(paired: dict[str, str]) -> None:
    code, data, err = json_out(["skill", "show"], paired)
    assert code == 0, err
    assert f"<!-- roonctl-skill-version: {__version__} -->" in data["content"]
    assert "roonctl watch" in data["content"]


def test_skill_install_to_a_directory(paired: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "skills"
    code, data, err = json_out(["skill", "install", "--target", str(target)], paired)
    assert code == 0, err
    written = target / "SKILL.md"
    assert written.exists()
    assert "roonctl" in written.read_text()
    assert data["targets"][0]["status"] == "written"


def test_skill_install_is_idempotent(paired: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "skills"
    assert json_out(["skill", "install", "--target", str(target)], paired)[0] == 0
    code, data, err = json_out(["skill", "install", "--target", str(target)], paired)
    assert code == 0, err
    assert data["targets"][0]["status"] == "current"


def test_skill_install_refuses_a_foreign_file(paired: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "skills"
    target.mkdir()
    (target / "SKILL.md").write_text("someone else's skill\n")
    code, _out, err = run_cli(["skill", "install", "--target", str(target)], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "skill_foreign_file"


def test_skill_install_dry_run(paired: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "skills"
    code, data, err = json_out(["--dry-run", "skill", "install", "--target", str(target)], paired)
    assert code == 0, err
    assert data["targets"][0]["written"] is False
    assert not (target / "SKILL.md").exists()


def test_skill_targets_reports_detection(paired: dict[str, str], tmp_path: Path) -> None:
    code, data, err = json_out(["skill", "targets"], {**paired, "HERMES_HOME": str(tmp_path / "hermes")})
    assert code == 0, err
    targets = {row["target"]: row for row in data["targets"]}
    assert targets["hermes"]["path"] == str(tmp_path / "hermes" / "skills" / "roonctl" / "SKILL.md")
    assert targets["hermes"]["status"] == "absent"


def test_art_writes_the_image(paired: dict[str, str], tmp_path: Path) -> None:
    out = tmp_path / "cover.jpg"
    code, data, err = json_out(["art", "--zone", "Zone One", "--out", str(out)], paired)
    assert code == 0, err
    assert out.read_bytes().startswith(b"\xff\xd8")
    assert data["bytes"] == len(out.read_bytes())
    assert data["content_type"] == "image/jpeg"


def test_image_fetch_by_key(paired: dict[str, str], tmp_path: Path) -> None:
    out = tmp_path / "key.jpg"
    code, data, err = json_out(["image", "--key", "img-kob", "--out", str(out)], paired)
    assert code == 0, err
    assert data["image_key"] == "img-kob"
    assert out.exists()


def test_art_missing_directory_is_a_not_found(paired: dict[str, str], tmp_path: Path) -> None:
    code, _out, err = run_cli(["art", "--zone", "Zone One", "--out", str(tmp_path / "nope" / "x.jpg")], paired)
    assert code == 5
    assert json.loads(err)["error"]["code"] == "directory_not_found"


def test_art_write_failure_leaves_the_old_file(paired: dict[str, str], tmp_path: Path, monkeypatch) -> None:
    """A failed image write must leave the destination untouched, not truncated."""
    out = tmp_path / "cover.jpg"
    out.write_bytes(b"old image")
    real_replace = os.replace

    def full_disk(source: str, destination: str, *args: object, **kwargs: object) -> None:
        if Path(destination).name == out.name:
            raise OSError(28, "No space left on device")
        real_replace(source, destination, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("roonctl.files.os.replace", full_disk)
    code, _out, err = run_cli(["art", "--zone", "Zone One", "--out", str(out)], paired)
    assert code == 1
    assert json.loads(err)["error"]["code"] == "image_unwritable", err
    assert out.read_bytes() == b"old image"
    leftovers = [path.name for path in tmp_path.iterdir() if path.name.startswith(".cover.jpg.")]
    assert leftovers == []


def test_config_env_overrides_file(tmp_path: Path, core: FakeRoonCore) -> None:
    config = tmp_path / "config.toml"
    save(Settings(path=config, cores={"wrong": CoreConfig(name="wrong", host="127.0.0.1", port=1)}))
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set("core-test-0001", TOKEN)
    env = {
        "ROONCTL_CONFIG": str(config),
        "ROONCTL_TOKENS": str(tokens.path),
        "ROONCTL_HOST": core.host,
        "ROONCTL_PORT": str(core.port),
    }
    code, data, err = json_out(["zones"], env)
    assert code == 0, err
    assert len(data) == 2


def test_load_rejects_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[general]\nfuture_option = 1\n")
    with pytest.raises(UsageError, match="unknown key"):
        load(path)


def test_token_store_repairs_mode(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    path.write_text('{"core-test-0001": "x"}')
    os.chmod(path, 0o644)
    audit = TokenStore(path).audit()
    assert audit["secure"] is True
    if os.name == "nt":
        # chmod only toggles the read-only attribute; audit reports the ACL contract.
        assert audit["mode"] is None
        return
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_every_click_leaf_has_a_spec(paired: dict[str, str]) -> None:
    import click

    from roonctl.cli import app

    def leaves(group: click.Group, prefix: str = "") -> set[str]:
        found: set[str] = set()
        for name, command in group.commands.items():
            path = f"{prefix}{name}"
            if isinstance(command, click.Group):
                found |= leaves(command, f"{path} ")
            else:
                found.add(path)
        return found

    assert leaves(app) == set(COMMANDS) - {"config", "skill"}


def test_image_sends_the_500_fit_default(paired: dict[str, str], core: FakeRoonCore, tmp_path: Path) -> None:
    out = tmp_path / "default.jpg"
    code, _data, err = json_out(["image", "--key", "img-kob", "--out", str(out)], paired)
    assert code == 0, err
    body = [body for name, body in core.calls if name == "get_image"][-1]
    assert (body["width"], body["height"], body["scale"]) == (500, 500, "fit")


def test_image_original_omits_width_height_and_scale(
    paired: dict[str, str], core: FakeRoonCore, tmp_path: Path
) -> None:
    out = tmp_path / "original.jpg"
    code, data, err = json_out(["image", "--key", "img-kob", "--out", str(out), "--original"], paired)
    assert code == 0, err
    body = [body for name, body in core.calls if name == "get_image"][-1]
    assert "width" not in body
    assert "height" not in body
    assert "scale" not in body
    assert data["bytes"] == len(out.read_bytes())


def test_original_rejects_explicit_dimensions(paired: dict[str, str], tmp_path: Path) -> None:
    code, _out, err = run_cli(
        ["image", "--key", "img-kob", "--out", str(tmp_path / "x.jpg"), "--original", "--width", "300"], paired
    )
    assert code == 2
    assert json.loads(err)["error"]["code"] == "invalid_image_size"


def test_skill_show_reference_prints_the_full_manual(paired: dict[str, str]) -> None:
    code, data, err = json_out(["skill", "show", "--reference"], paired)
    assert code == 0, err
    assert data["path"].endswith("REFERENCE.md")
    assert f"<!-- roonctl-skill-version: {__version__} -->" in data["content"]
    assert "## Roon API limits" in data["content"]
    assert "never starts audible playback without the user's explicit request" in data["content"]
    plain_code, plain_out, plain_err = run_cli(["skill", "show", "--reference"], {**paired, "ROONCTL_JSON": "0"})
    assert plain_code == 0, plain_err
    assert plain_out == data["content"]


def test_skill_install_writes_the_reference_beside_the_skill(paired: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "skills"
    code, data, err = json_out(["skill", "install", "--target", str(target)], paired)
    assert code == 0, err
    assert (target / "SKILL.md").exists()
    reference = target / "reference.md"
    assert reference.exists()
    assert "## Roon API limits" in reference.read_text(encoding="utf-8")
    assert data["targets"][0]["action"] == "created"
    code, again, err = json_out(["skill", "install", "--target", str(target)], paired)
    assert code == 0, err
    assert again["targets"][0]["action"] == "unchanged"


def test_skill_install_repairs_a_missing_or_stale_reference(paired: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "skills"
    assert json_out(["skill", "install", "--target", str(target)], paired)[0] == 0
    reference = target / "reference.md"
    installed = skillcmd.Target("skills", "skill", target / "SKILL.md")
    reference.write_text("<!-- roonctl-skill-version: 0.0.1 -->\nold\n", encoding="utf-8")
    assert skillcmd.inspect(installed).status == "outdated"
    code, data, err = json_out(["skill", "install", "--target", str(target)], paired)
    assert code == 0, err
    assert data["targets"][0]["action"] == "updated"
    assert "## Roon API limits" in reference.read_text(encoding="utf-8")
    reference.unlink()
    assert skillcmd.inspect(installed).status == "outdated"
    code, data, err = json_out(["skill", "install", "--target", str(target)], paired)
    assert code == 0, err
    assert data["targets"][0]["action"] == "updated"
    assert reference.exists()


def test_skill_install_refuses_a_foreign_reference_without_force(paired: dict[str, str], tmp_path: Path) -> None:
    target = tmp_path / "skills"
    target.mkdir()
    (target / "SKILL.md").write_text(skillcmd.render_skill(), encoding="utf-8")
    (target / "reference.md").write_text("someone else's notes\n", encoding="utf-8")
    code, _out, err = run_cli(["skill", "install", "--target", str(target)], paired)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "skill_foreign_file"
    assert (target / "reference.md").read_text() == "someone else's notes\n"
    code, data, err = json_out(["skill", "install", "--target", str(target), "--force"], paired)
    assert code == 0, err
    assert data["targets"][0]["action"] == "updated"
    assert "## Roon API limits" in (target / "reference.md").read_text(encoding="utf-8")


def test_skill_targets_report_the_reference_path(paired: dict[str, str], tmp_path: Path) -> None:
    code, data, err = json_out(["skill", "targets"], {**paired, "HERMES_HOME": str(tmp_path / "hermes")})
    assert code == 0, err
    targets = {row["target"]: row for row in data["targets"]}
    assert targets["hermes"]["reference_path"] == str(tmp_path / "hermes" / "skills" / "roonctl" / "reference.md")
    assert targets["aider"]["reference_path"] is None
