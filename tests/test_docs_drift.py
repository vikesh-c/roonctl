"""The docs must match the code: generated reference, module table, links and claims."""

from __future__ import annotations

import ast
import importlib.metadata
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import roonctl

from .helpers import run_cli

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "roonctl"
DOCS_REFERENCE = re.compile(r"(?<![\w./])docs/[a-z0-9-]+\.md")
PY_MODULE = re.compile(r"[a-z0-9_]+\.py")


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_generated_command_docs_are_current() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/gen-command-docs.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_generated_header_names_only_real_global_options() -> None:
    header = _read("docs/commands.md").split("## ", 1)[0]
    result = subprocess.run(
        [sys.executable, "-c", "from roonctl.cli import app; print('\\n'.join(o for p in app.params for o in p.opts))"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    real = set(result.stdout.split())
    documented = set(re.findall(r"`(--[a-z-]+)`", header))
    assert documented <= real, f"header invents options: {sorted(documented - real)}"


def test_architecture_layer_table_names_every_module() -> None:
    architecture = _read("ARCHITECTURE.md")
    block = architecture.split("## Layers", 1)[1].split("```", 2)[1]
    named = set(PY_MODULE.findall(block))
    for name in sorted(named):
        assert (SRC / name).exists(), f"ARCHITECTURE.md names a missing module: {name}"
    on_disk = {
        path.name
        for path in SRC.rglob("*.py")
        if path.name not in {"__init__.py", "__main__.py"} and path.parent == SRC
    }
    unlisted = sorted(name for name in on_disk if name not in architecture)
    assert not unlisted, f"modules missing from ARCHITECTURE.md: {unlisted}"


def test_every_docs_reference_exists() -> None:
    texts = ["README.md", "ARCHITECTURE.md", "SECURITY.md", "CHANGELOG.md"]
    texts += [str(path.relative_to(ROOT)) for path in SRC.rglob("*.py")]
    for name in texts:
        for reference in DOCS_REFERENCE.findall(_read(name)):
            assert (ROOT / reference).exists(), f"{name} points at missing {reference}"


def test_security_doc_points_at_github_private_reporting() -> None:
    security = _read("SECURITY.md")
    assert "email the maintainers" not in security
    assert "security/advisories/new" in security


def test_version_is_declared_once_and_metadata_agrees() -> None:
    project = tomllib.loads(_read("pyproject.toml"))["project"]
    assert project.get("dynamic") == ["version"]
    assert "version" not in project, "pyproject.toml declares a second version"
    assert importlib.metadata.version("roonctl") == roonctl.__version__


def test_the_installer_and_readme_never_pin_a_stale_version() -> None:
    """The installer tracks the latest release; the one remaining doc tag is current."""
    version = roonctl.__version__
    install_tag = re.compile(r"(?<![\w.])v(\d+\.\d+\.\d+)(?![\w.])")
    installer = _read("install.sh")
    assert "ROONCTL_REF:-v" not in installer, "install.sh pins a tag again"
    assert "uv tool install --force roonctl" in installer, "install.sh no longer installs from PyPI"
    for name in ("install.sh", "README.md"):
        stale = {tag for tag in install_tag.findall(_read(name)) if tag != version}
        assert not stale, f"{name} pins {sorted(stale)}; the project version is {version}"
    assert "raw.githubusercontent.com/vikesh-c/roonctl/main/install.sh" in _read("README.md")


def _root_help() -> str:
    code, out, err = run_cli(["--help"], {})
    assert code == 0, err
    return out


def _quick_start_block(help_text: str) -> str:
    block = re.search(r"Quick start:\n((?:  .*\n?)+)", help_text)
    assert block, help_text
    return block.group(1)


def test_help_quick_start_is_discover_pair_zones() -> None:
    help_text = _root_help()
    quick = _quick_start_block(help_text)
    assert re.findall(r"\broonctl ([a-z][a-z -]*)", quick) == ["discover", "pair", "zones"]
    fallback = help_text.split(quick, 1)[1]
    assert "config core add main --host" in fallback
    assert "roonctl pair --core main" in fallback


def test_help_quick_start_matches_the_readme_quick_start() -> None:
    readme = _read("README.md").split("## Quick start", 1)[1].split("\n## ", 1)[0]
    positions = []
    for command in ("roonctl discover", "roonctl pair", "roonctl zones"):
        assert command in readme, f"README Quick start omits {command}"
        positions.append(readme.index(command))
    assert positions == sorted(positions), "README Quick start is not discover, pair, zones"


def test_documented_coverage_floor_matches_pyproject() -> None:
    floor = tomllib.loads(_read("pyproject.toml"))["tool"]["coverage"]["report"]["fail_under"]
    for name in ("README.md", "CONTRIBUTING.md"):
        assert f"minimum {floor}%" in _read(name), f"{name} does not quote the {floor}% floor"


def test_watch_failure_tail_claims_match_the_defaults() -> None:
    """The silent-Core numbers in the docs are computed from the real defaults."""
    from roonctl.watch import WatchOptions, silent_detection_seconds, silent_exit_seconds

    defaults = WatchOptions()
    fast = WatchOptions(keepalive=1.0, ping_timeout=1.0)
    assert silent_detection_seconds(defaults) == 12.0
    expected = {
        "default": round(silent_exit_seconds(defaults)),
        "quiet": round(silent_exit_seconds(defaults, reconnect=False)),
        "fast": round(silent_exit_seconds(fast)),
        "fast_quiet": round(silent_exit_seconds(fast, reconnect=False)),
    }
    for name in ("ARCHITECTURE.md", "docs/agent-usage.md", "src/roonctl/data/REFERENCE.md"):
        text = " ".join(_read(name).split())
        claim = re.search(r"silent Core reaches exit 3 in about (\d+) s", text)
        assert claim, f"{name} does not state the default silent-Core exit time"
        assert int(claim.group(1)) == expected["default"], f"{name} quotes {claim.group(1)} s"
        quiet = re.search(r"about (\d+) s with `--no-reconnect`", text)
        assert quiet and int(quiet.group(1)) == expected["quiet"], f"{name} quotes the wrong --no-reconnect tail"
        quick = re.search(r"about (\d+) s \((\d+) s with `--no-reconnect`\)", text)
        assert quick, f"{name} does not state the fast-fail tail"
        assert (int(quick.group(1)), int(quick.group(2))) == (expected["fast"], expected["fast_quiet"])
    for flag in ("--keepalive 1 --ping-timeout 1", "--no-reconnect"):
        assert flag in " ".join(_read("src/roonctl/data/REFERENCE.md").split())


def _documented_flags(text: str) -> set[str]:
    return set(re.findall(r"`(--[a-z][a-z-]+)", text))


def test_every_flag_named_in_the_skill_and_agent_docs_exists() -> None:
    """Prose must not invent an option: `--ping-timeout` was once documented before it existed."""
    import click

    from roonctl.cli import app

    real: set[str] = set()

    def walk(command: click.Command) -> None:
        for param in command.params:
            real.update(getattr(param, "opts", []))
            real.update(getattr(param, "secondary_opts", []))
        if isinstance(command, click.Group):
            for child in command.commands.values():
                walk(child)

    walk(app)
    for name in ("src/roonctl/data/SKILL.md", "src/roonctl/data/REFERENCE.md", "docs/agent-usage.md"):
        documented = _documented_flags(_read(name))
        invented = sorted(documented - real)
        assert not invented, f"{name} names options the CLI does not have: {invented}"


def test_contributing_gate_steps_match_check_sh() -> None:
    labels = re.findall(r'echo "== (.+?) =="', _read("scripts/check.sh"))
    section = _read("CONTRIBUTING.md").split("`scripts/check.sh` runs, in order:", 1)[1]
    steps = re.findall(r"^\d+\. `(.+?)`", section, flags=re.MULTILINE)
    assert len(labels) == len(steps), f"check.sh has {len(labels)} steps, CONTRIBUTING lists {len(steps)}"
    expected = ["uv sync --locked", "ruff check", "ruff format --check", "mypy", "gen-command-docs.py", "pytest"]
    for step, command in zip(steps, expected, strict=True):
        assert command in step, f"CONTRIBUTING step {step!r} should name {command!r}"
    words = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
    assert f"All {words[len(labels)]} must pass" in section


def test_release_doc_does_not_claim_a_signature_nothing_produces() -> None:
    contributing = _read("CONTRIBUTING.md")
    assert "signed tag" not in contributing
    assert "annotated tag" in contributing
    assert "git tag -a" in contributing


def test_documented_suite_budget_matches_the_gate() -> None:
    budget = int(re.search(r"SUITE_BUDGET_SECONDS=(\d+)", _read("scripts/check.sh")).group(1))
    contributing = _read("CONTRIBUTING.md")
    claimed = int(re.search(r"suite under roughly (\d+) seconds", contributing).group(1))
    assert claimed == budget, "CONTRIBUTING's suite time and check.sh's budget disagree"
    serial = re.search(r"serial run.*?about (\d+) seconds", " ".join(contributing.split()))
    assert serial, "CONTRIBUTING does not state the serial suite time"
    assert int(serial.group(1)) <= budget, "the documented serial time is over the gate's budget"


def test_install_docs_use_the_locked_sync() -> None:
    for name in ("README.md", "CONTRIBUTING.md"):
        text = _read(name)
        assert "uv sync --locked" in text, f"{name} does not use the committed lockfile"
        assert "uv pip install -e" not in text


def test_matrix_syncs_each_leg_once_and_skips_the_nested_sync() -> None:
    matrix = _read("scripts/check-matrix.sh")
    assert 'UV_PROJECT_ENVIRONMENT="$venv" uv sync --locked --extra dev --python "$version"' in matrix
    assert "ROONCTL_SKIP_UV_SYNC=1" in matrix
    assert "ROONCTL_SKIP_UV_SYNC" in _read("scripts/check.sh")
    assert "ROONCTL_SKIP_UV_SYNC" in _read("CONTRIBUTING.md")


WORD_NUMBERS = {
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}


def test_readme_load_proven_count_matches_skill_targets() -> None:
    """The README's count is a measurement, so read it from the command it describes."""
    with tempfile.TemporaryDirectory() as home:
        code, out, err = run_cli(["skill", "targets", "--json"], {"HOME": home, "USERPROFILE": home})
    assert code == 0, err
    rows = json.loads(out)["targets"]
    actual = sum(1 for row in rows if row["load_proven"])
    claim = re.search(r"(\w+) rows are\s+load-proven", _read("README.md"))
    assert claim, "README no longer states how many rows are load-proven"
    word = claim.group(1).lower()
    claimed = WORD_NUMBERS.get(word, int(word) if word.isdigit() else None)
    assert claimed == actual, f"README claims {claim.group(1)} load-proven rows; skill targets has {actual}"


def test_changelog_current_version_test_count_matches_collection() -> None:
    version_match = re.search(r'__version__ = "([^"]+)"', _read("src/roonctl/__init__.py"))
    assert version_match, "src/roonctl/__init__.py has no __version__"
    version = version_match.group(1)
    section = _read("CHANGELOG.md").split(f"## [{version}]", 1)
    assert len(section) == 2, f"CHANGELOG.md has no {version} section"
    body = section[1].split("\n## [", 1)[0]
    claimed = {int(count) for count in re.findall(r"(\d+) tests", body)}
    assert claimed, f"the {version} changelog entry does not state a test count"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"(\d+) tests? collected", result.stdout)
    assert match, result.stdout + result.stderr
    actual = int(match.group(1))
    assert claimed == {actual}, f"CHANGELOG claims {sorted(claimed)} tests; collection has {actual}"


def _internal_imports(path: Path, level: int) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level == level and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_the_cli_is_only_a_consumer_in_the_import_graph() -> None:
    """Dependencies point downward: no library module imports the CLI or its renderers."""
    offenders: list[str] = []
    for path in sorted(SRC.glob("*.py")):
        if path.name == "__main__.py":  # the console-script entry point
            continue
        imports = _internal_imports(path, 1)
        offenders.extend(
            f"{path.name} imports {banned}" for banned in ("cli", "render", "schemas", "spec") if banned in imports
        )
    assert not offenders, "; ".join(offenders)


def test_the_protocol_layer_knows_nothing_above_it() -> None:
    """moo.py sits at the bottom: framing may use errors, never services or models."""
    imports = _internal_imports(SRC / "moo.py", 1)
    assert imports <= {"errors"}, f"moo.py imports {sorted(imports - {'errors'})}"


def _architecture_bands() -> dict[str, int]:
    """The band number of each module as drawn in ARCHITECTURE.md (0 is the top)."""
    block = _read("ARCHITECTURE.md").split("## Layers", 1)[1].split("```", 2)[1]
    bands: dict[str, int] = {}
    band = 0
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith(("├", "└")):
            band += 1
        for name in re.findall(r"([a-z_]+)(?:\.py|/)", line):
            bands[name] = band
    return bands


def test_the_drawn_bands_match_the_import_graph() -> None:
    """An import may only point at the same band or a lower one, as the drawing says."""
    bands = _architecture_bands()
    assert bands["moo"] < bands["errors"], "errors.py must be drawn below moo.py"
    offenders: list[str] = []
    for path in sorted(SRC.glob("*.py")):
        if path.name == "__main__.py":
            continue
        name = path.stem
        for target in sorted(_internal_imports(path, 1)):
            if target == name or target not in bands or name not in bands:
                continue
            if bands[target] < bands[name]:
                offenders.append(f"{name}.py (band {bands[name]}) imports {target}.py (band {bands[target]})")
    assert not offenders, "; ".join(offenders)


def test_the_skill_quick_start_stays_short_and_points_at_the_reference() -> None:
    skill = _read("src/roonctl/data/SKILL.md")
    reference = _read("src/roonctl/data/REFERENCE.md")
    assert len(skill.encode("utf-8")) <= 4500, "the quick start has grown past its budget"
    assert "roonctl skill show --reference" in skill
    assert "reference.md" in skill
    for section in ("## Roon API limits", "## Install this skill into other agents", "## Watch", "## Safety"):
        assert section in reference
    for flag in ("--compact", "--terse"):
        assert flag in skill and flag in reference


def _registry_paths() -> list[tuple[str, ...]]:
    """Every command and group in the registry (`commands --json`), as word tuples."""
    code, out, err = run_cli(["commands", "--json"], {})
    assert code == 0, err
    return [tuple(entry["path"].split()) for entry in json.loads(out)["commands"]]


def _mentions(text: str, phrase: str, *, lead: str = "") -> bool:
    """Whether ``phrase`` appears as whole words, after ``lead`` when one is given."""
    return re.search(rf"{lead}(?<![\w-]){re.escape(phrase)}(?![\w-])", text) is not None


def _readme_rows(readme: str) -> list[set[str]]:
    """The backticked names in each row of the README command table."""
    table = readme.split("\n## Commands\n", 1)[1].split("\n### ", 1)[0]
    rows = [line for line in table.splitlines() if line.startswith("|")]
    return [set(re.findall(r"`([a-z][a-z-]*)`", row)) for row in rows[2:]]


def readme_table_gaps(readme: str, paths: list[tuple[str, ...]]) -> list[str]:
    """Commands the README table omits: each top-level name, and a group's direct children.

    A child must sit in its parent's row, so `path` under `config` cannot be satisfied
    by `skill path`. Deeper levels (`config core add`) are the reference's job.
    """
    rows = _readme_rows(readme)
    gaps: list[str] = []
    for path in (p for p in paths if len(p) <= 2):
        row = next((names for names in rows if path[0] in names), None)
        if row is None or path[-1] not in row:
            gaps.append(" ".join(path))
    return gaps


def reference_gaps(reference: str, paths: list[tuple[str, ...]]) -> list[str]:
    """Commands the agent reference never names in full (`config core add`)."""
    return [" ".join(path) for path in paths if not _mentions(reference, " ".join(path))]


# The commands the quick start exists to route an agent to; the rest live in REFERENCE.md.
SKILL_ROUTES = [
    *("discover", "pair", "status", "commands", "zones", "browse", "search", "play", "play-radio", "play-all"),
    *("action", "volume", "transfer", "watch", "stats", "radio-now", "config core add", "skill show"),
]


def skill_gaps(skill: str, routes: list[str]) -> list[str]:
    """Routed commands the skill neither runs (`roonctl radio-now`) nor names in code (`play-all`)."""
    return [route for route in routes if not _mentions(skill, route, lead="(?:roonctl |`)")]


def test_every_command_is_in_the_readme_table_and_the_reference() -> None:
    paths = _registry_paths()
    assert ("radio-now",) in paths and ("config", "core", "add") in paths
    assert readme_table_gaps(_read("README.md"), paths) == []
    assert reference_gaps(_read("src/roonctl/data/REFERENCE.md"), paths) == []


def test_the_skill_names_every_command_it_routes_to() -> None:
    registered = {" ".join(path) for path in _registry_paths()}
    assert set(SKILL_ROUTES) <= registered, "SKILL_ROUTES names a command that does not exist"
    assert skill_gaps(_read("src/roonctl/data/SKILL.md"), SKILL_ROUTES) == []


def _without_lines(text: str, marker: str) -> str:
    return "\n".join(line for line in text.splitlines() if marker not in line)


def test_the_docs_checks_catch_a_deleted_mention() -> None:
    """The README `Discover` and `Media` rows and the skill's `radio-now` lines must matter."""
    paths = _registry_paths()
    readme = _read("README.md")
    assert readme_table_gaps(_without_lines(readme, "| Discover |"), paths) == ["stats", "radio-now"]
    assert readme_table_gaps(_without_lines(readme, "| Media |"), paths) == ["art", "image"]
    assert skill_gaps(_without_lines(_read("src/roonctl/data/SKILL.md"), "radio-now"), SKILL_ROUTES) == ["radio-now"]
    reference = _read("src/roonctl/data/REFERENCE.md")
    assert reference_gaps(reference.replace("roonctl auto-radio", "roonctl"), paths) == ["auto-radio"]
    assert reference_gaps(reference.replace("config core remove NAME", ""), paths) == ["config core remove"]
