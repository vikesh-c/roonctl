"""The agent target table and the installer semantics around it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from roonctl import skilltargets
from roonctl.cli import skillcmd
from roonctl.errors import NotFoundError, UsageError

from .helpers import json_out, run_cli

ALL_ENV_VARS = (
    "HERMES_HOME",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "OPENCLAW_STATE_DIR",
    "OPENCLAW_HOME",
    "GROK_HOME",
    "PI_CODING_AGENT_DIR",
    "XDG_CONFIG_HOME",
    "GEMINI_CLI_HOME",
    "COPILOT_HOME",
    "CLINE_DIR",
    "CONTINUE_GLOBAL_DIR",
    "QWEN_HOME",
    "CRUSH_SKILLS_DIR",
    "JUNIE_HOME",
    "CURSOR_HOME",
    # Windows: expanduser reads USERPROFILE, not HOME, and %APPDATA% is a real
    # per-user folder. Every test that installs or lists targets must stay in tmp.
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
)


@pytest.fixture
def fake_home(monkeypatch, tmp_path: Path) -> dict[str, str]:
    """A home directory with no agent installed, and no env override leaking in."""
    for name in ALL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    appdata = tmp_path / "AppData" / "Roaming"
    localappdata = tmp_path / "AppData" / "Local"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(localappdata))
    return {
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(localappdata),
        "PATH": "/usr/bin:/bin",
    }


def test_the_table_has_every_id_once_and_a_supported_kind() -> None:
    ids = [platform.id for platform in skilltargets.PLATFORMS]
    assert len(ids) == len(set(ids))
    assert len(ids) >= 33
    assert {platform.kind for platform in skilltargets.PLATFORMS} <= {"skill", "file"}
    assert all(platform.docs for platform in skilltargets.PLATFORMS)
    assert all(platform.fetched == skilltargets.FETCHED for platform in skilltargets.PLATFORMS)
    assert {platform.id for platform in skilltargets.PLATFORMS if platform.load_proven} == {
        "hermes",
        "codex",
        "agents",
        "gemini-cli",
        "openclaw",
        "grok-build",
        "oh-my-pi",
        "pi",
        "opencode",
        "goose",
    }


def test_expand_uses_the_environment_inside_a_fallback_chain(monkeypatch, tmp_path: Path) -> None:
    agent = tmp_path / "srv" / "agent"
    state = tmp_path / "var" / "openclaw"
    monkeypatch.delenv("OPENCLAW_STATE_DIR", raising=False)
    monkeypatch.setenv("OPENCLAW_HOME", str(agent))
    assert skilltargets.expand("{OPENCLAW_STATE_DIR|{OPENCLAW_HOME|~}/.openclaw}/skills") == agent / ".openclaw/skills"
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(state))
    assert skilltargets.expand("{OPENCLAW_STATE_DIR|{OPENCLAW_HOME|~}/.openclaw}/skills") == state / "skills"


def test_expand_ignores_a_relative_environment_value(monkeypatch) -> None:
    monkeypatch.setenv("HERMES_HOME", "relative/hermes")
    assert skilltargets.expand("{HERMES_HOME|~/.hermes}/skills") == Path.home() / ".hermes/skills"


def test_windows_paths_come_from_the_documented_override(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(skilltargets, "IS_WINDOWS", True)
    appdata = tmp_path / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata))
    windsurf = skilltargets.BY_ID["windsurf"]
    assert skilltargets.path_template(windsurf) == "{APPDATA|~/.config}/devin/skills/roonctl/SKILL.md"
    assert skilltargets.path_of(windsurf) == appdata / "devin" / "skills" / "roonctl" / "SKILL.md"
    # Rows without an override keep their Unix path, which already uses ~.
    assert skilltargets.path_template(skilltargets.BY_ID["hermes"]) == skilltargets.BY_ID["hermes"].path


def test_windows_detection_uses_the_appdata_folders(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(skilltargets, "IS_WINDOWS", True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    appdata = tmp_path / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata))
    zed = skilltargets.BY_ID["zed"]
    assert skilltargets.detected(zed) is False
    (appdata / "Zed").mkdir(parents=True)
    assert skilltargets.detected(zed) is True
    assert skilltargets.detect_dirs_for(windsurf := skilltargets.BY_ID["windsurf"]) == (
        windsurf.detect_dirs + windsurf.windows_detect_dirs
    )


def test_all_expands_and_skips_archived_products(capsys) -> None:
    picked = skillcmd.resolve_targets(["all"])
    names = [target.name for target in picked]
    assert "roo-code" not in names
    assert "hermes" in names and "trae" in names and "mistral-vibe" in names
    assert len(picked) == len(skilltargets.PLATFORMS) - 1
    assert "skipped roo-code (archived)" in capsys.readouterr().err


def test_naming_an_archived_product_still_installs_it() -> None:
    assert skillcmd.resolve_target("roo-code").name == "roo-code"


def test_detected_returns_the_agents_that_are_present(monkeypatch) -> None:
    monkeypatch.setattr(skillcmd, "platform_detected", lambda platform: platform.id in {"hermes", "codex"})
    assert [target.name for target in skillcmd.resolve_targets(["detected"])] == ["hermes", "codex"]


def test_detected_with_nothing_present_is_a_not_found_error(monkeypatch) -> None:
    monkeypatch.setattr(skillcmd, "platform_detected", lambda _platform: False)
    with pytest.raises(NotFoundError) as excinfo:
        skillcmd.resolve_targets(["detected"])
    assert excinfo.value.code == "no_target_detected"


def test_an_unknown_word_is_a_typo_not_a_directory() -> None:
    with pytest.raises(UsageError) as excinfo:
        skillcmd.resolve_target("opencod")
    assert excinfo.value.code == "unknown_target"
    assert "opencode" in excinfo.value.message


def test_a_path_target_is_a_skill_or_a_block_file(tmp_path: Path) -> None:
    skill_target = skillcmd.resolve_target(str(tmp_path / "somewhere"))
    assert skill_target.kind == "skill" and skill_target.path == tmp_path / "somewhere" / "SKILL.md"
    block = skillcmd.resolve_target(str(tmp_path / "AGENTS.md"))
    assert block.kind == "block" and block.path.name == "AGENTS.md"


def test_install_all_writes_every_documented_path_once(fake_home: dict[str, str]) -> None:
    code, data, err = json_out(["skill", "install", "--target", "all"], fake_home)
    assert code == 0, err
    installed = {row["path"] for row in data["targets"]}
    assert len(installed) == len(data["targets"])
    assert len(installed) == len(skilltargets.PLATFORMS) - 1 - 4  # five targets share ~/.agents/skills
    for row in data["targets"]:
        assert Path(row["path"]).is_file()
        assert row["action"] in {"created", "updated", "unchanged"}
    shared = [row for row in data["targets"] if "agents" in row["targets"]]
    assert len(shared) == 1
    assert set(shared[0]["targets"]) == {"agents", "codex", "goose", "zed", "warp"}
    aider = next(row for row in data["targets"] if row["target"] == "aider")
    text = Path(aider["path"]).read_text()
    assert text.startswith("<!-- roonctl-skill-version:")
    assert text.count("roonctl-skill-version:") == 1
    assert not text.startswith("---\n")
    assert "read: [~/.aider/roonctl-CONVENTIONS.md]" in aider["next"]


def test_install_is_idempotent_and_reports_unchanged(fake_home: dict[str, str]) -> None:
    assert run_cli(["skill", "install", "--target", "hermes"], fake_home)[0] == 0
    code, data, err = json_out(["skill", "install", "--target", "hermes"], fake_home)
    assert code == 0, err
    assert data["targets"][0]["action"] == "unchanged"
    assert data["targets"][0]["written"] is False


def test_status_reports_an_outdated_stamp(fake_home: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / ".hermes" / "skills" / "roonctl" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\nname: roonctl\ndescription: an old copy\n---\n<!-- roonctl-skill-version: 0.0.1 -->\nold body\n"
    )
    code, data, err = json_out(["skill", "targets"], fake_home)
    assert code == 0, err
    hermes = next(row for row in data["targets"] if row["target"] == "hermes")
    assert hermes["status"] == "outdated"
    assert hermes["installed_version"] == "0.0.1"
    assert hermes["detected"] is True  # the HERMES_HOME folder exists


def test_status_reads_a_stamp_below_the_intro(fake_home: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / ".hermes" / "skills" / "roonctl" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\nname: roonctl\ndescription: an old copy\n---\n\n# roonctl\n\nSome prose.\n\n"
        "<!-- roonctl-skill-version: 0.0.1 -->\nold body\n"
    )
    code, data, err = json_out(["skill", "targets"], fake_home)
    assert code == 0, err
    hermes = next(row for row in data["targets"] if row["target"] == "hermes")
    assert hermes["status"] == "outdated"
    assert hermes["installed_version"] == "0.0.1"


def test_status_reads_a_stamp_from_a_crlf_file(fake_home: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / ".hermes" / "skills" / "roonctl" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(
        b"---\r\nname: roonctl\r\ndescription: an old copy\r\n---\r\n"
        b"<!-- roonctl-skill-version: 0.0.1 -->\r\nold body\r\n"
    )
    code, data, err = json_out(["skill", "targets"], fake_home)
    assert code == 0, err
    hermes = next(row for row in data["targets"] if row["target"] == "hermes")
    assert hermes["status"] == "outdated"
    assert hermes["installed_version"] == "0.0.1"


def test_install_refuses_a_foreign_skill_md(fake_home: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / ".hermes" / "skills" / "roonctl" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("someone else's skill\n")
    code, _data, err = json_out(["skill", "install", "--target", "hermes"], fake_home)
    assert code == 2
    assert json.loads(err)["error"]["code"] == "skill_foreign_file"
    assert path.read_text() == "someone else's skill\n"


def test_install_force_overwrites_a_foreign_file(fake_home: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / ".hermes" / "skills" / "roonctl" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("someone else's skill\n")
    code, data, err = json_out(["skill", "install", "--target", "hermes", "--force"], fake_home)
    assert code == 0, err
    assert data["targets"][0]["action"] == "updated"
    assert "name: roonctl" in path.read_text()


def test_block_target_appends_once_and_updates_in_place(fake_home: dict[str, str], tmp_path: Path) -> None:
    agents = tmp_path / "AGENTS.md"
    agents.write_text("# House rules\n\nBe kind.\n")
    code, data, err = json_out(["skill", "install", "--target", str(agents)], fake_home)
    assert code == 0, err
    assert data["targets"][0]["kind"] == "block"
    first = agents.read_text()
    assert first.startswith("# House rules\n\nBe kind.\n")
    assert first.count(skillcmd.BEGIN) == 1 and first.count(skillcmd.END) == 1
    assert first.count("roonctl-skill-version:") == 1
    code, data, err = json_out(["skill", "install", "--target", str(agents)], fake_home)
    assert code == 0, err
    assert data["targets"][0]["action"] == "unchanged"
    assert agents.read_text() == first


def test_dry_run_writes_nothing(fake_home: dict[str, str], tmp_path: Path) -> None:
    code, data, err = json_out(["skill", "install", "--target", "hermes", "--dry-run"], fake_home)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["targets"][0]["written"] is False
    assert not (tmp_path / ".hermes" / "skills" / "roonctl" / "SKILL.md").exists()
