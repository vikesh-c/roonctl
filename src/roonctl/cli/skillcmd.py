"""Bundle and install the portable agent skill.

The skill is two files inside the package - a quick-start ``SKILL.md`` and the full
``REFERENCE.md`` - so ``pip install roonctl`` puts them on disk wherever the CLI goes.
Targets come from :mod:`roonctl.skilltargets`, one row per agent or editor, with the
install path taken from that product's documentation. Skill-folder targets receive the
reference beside ``SKILL.md``; single-file targets get the quick start only, and the
reference stays one command away (``roonctl skill show --reference``). An existing file
that roonctl did not write is never overwritten without ``--force``.
"""

from __future__ import annotations

import contextlib
import difflib
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

import click

from .. import __version__
from ..errors import NotFoundError, UsageError
from ..skilltargets import FETCHED, IDS, PLATFORMS, Platform, path_of
from ..skilltargets import detected as platform_detected
from . import State, emit

STAMP_PATTERN = re.compile(r"<!-- roonctl-skill-version: (\S+) -->")
_STAMP_LINE = re.compile(STAMP_PATTERN.pattern + r"\r?\n")
_FRONTMATTER = re.compile(r"\A(---\n.*?\n---\n)(.*)\Z", re.DOTALL)
BEGIN, END = "<!-- roonctl:begin -->", "<!-- roonctl:end -->"
BLOCK_FILES = ("AGENTS.md", "CLAUDE.md")


def skill_text() -> str:
    resource = files("roonctl").joinpath("data/SKILL.md")
    try:
        return resource.read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError) as exc:  # pragma: no cover - broken install
        raise NotFoundError("skill_missing", "this installation does not contain the bundled skill") from exc


def skill_path() -> Path:
    resource = files("roonctl").joinpath("data/SKILL.md")
    return Path(str(resource))


def reference_text() -> str:
    resource = files("roonctl").joinpath("data/REFERENCE.md")
    try:
        return resource.read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError) as exc:  # pragma: no cover - broken install
        raise NotFoundError("skill_missing", "this installation does not contain the bundled skill reference") from exc


def reference_path() -> Path:
    resource = files("roonctl").joinpath("data/REFERENCE.md")
    return Path(str(resource))


def render_reference() -> str:
    text = reference_text()
    stamp = STAMP_PATTERN.search(text)
    if stamp is None or stamp.group(1) != __version__:
        raise UsageError(
            "the bundled skill reference stamp does not match the client version",
            hint="this is a packaging bug; reinstall roonctl",
            code="skill_stamp_mismatch",
        )
    return text


def _split(text: str) -> tuple[str, str]:
    match = _FRONTMATTER.match(text)
    if not match:
        raise UsageError(
            "the bundled SKILL.md has no frontmatter",
            hint="this is a packaging bug; reinstall roonctl",
            code="skill_invalid",
        )
    return match.group(1), match.group(2)


def _stamp() -> str:
    return f"<!-- roonctl-skill-version: {__version__} -->\n"


def render_skill() -> str:
    text = skill_text()
    stamp = STAMP_PATTERN.search(text)
    if stamp is None or stamp.group(1) != __version__:
        raise UsageError(
            "the bundled skill stamp does not match the client version",
            hint="this is a packaging bug; reinstall roonctl",
            code="skill_stamp_mismatch",
        )
    return text


def _body() -> str:
    """The bundled body without the frontmatter or the version stamp the renderers add."""
    _, body = _split(skill_text())
    return _STAMP_LINE.sub("", body, count=1)


def render_file() -> str:
    return _stamp() + _body()


def render_block(newline: str = "\n") -> str:
    return f"{BEGIN}\n{_stamp()}{_body().rstrip()}\n{END}".replace("\n", newline)


def _newline(text: str) -> str:
    """The line ending most of the file uses, so a block does not restyle the file."""
    return "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"


@dataclass(frozen=True)
class Target:
    name: str
    # skill: SKILL.md; file: the same body, no frontmatter; block: a section of AGENTS.md
    kind: str
    path: Path
    detected: bool = False
    platform: Platform | None = None


def named_targets() -> list[Target]:
    return [
        Target(platform.id, platform.kind, path_of(platform), platform_detected(platform), platform)
        for platform in PLATFORMS
    ]


def _is_path(value: str) -> bool:
    return bool(re.search(r"[/\\]", value)) or value.startswith(("~", ".")) or value.endswith(".md")


def resolve_target(value: str) -> Target:
    """A platform id, else a path. A word that is neither is a typo, never a folder to create."""
    for target in named_targets():
        if target.name == value:
            return target
    if not _is_path(value):
        close = difflib.get_close_matches(value, IDS, n=1)
        guess = f"; did you mean {close[0]!r}?" if close else ""
        raise UsageError(
            f"unknown target {value!r}{guess}",
            hint=f"targets: {', '.join(IDS)}, all, detected; a path needs a / or a leading . or ~ (./name)",
            code="unknown_target",
        )
    path = Path(os.path.expanduser(value))
    if not path.is_absolute():
        path = Path.cwd() / path
    if path.name in BLOCK_FILES:
        return Target(value, "block", path)
    return Target(value, "skill", path if path.name == "SKILL.md" else path / "SKILL.md")


REFERENCE_NAME = "reference.md"


def companion_path(target: Target) -> Path | None:
    """Where a target's reference ships: beside SKILL.md in a skill folder, else nowhere."""
    if target.kind != "skill":
        return None
    return target.path.parent / REFERENCE_NAME


def resolve_targets(values: list[str]) -> list[Target]:
    """Expand ``all`` and ``detected``, keep the order given and drop repeats."""
    named = named_targets()
    picked: dict[str, Target] = {}
    for value in values:
        if value == "all":
            found = every(named)
        elif value == "detected":
            found = [target for target in named if target.detected]
        else:
            found = [resolve_target(value)]
        for target in found:
            picked.setdefault(target.name, target)
    if not picked:
        raise NotFoundError(
            "no_target_detected",
            "no agent was detected on this machine",
            hint="name one with --target NAME, or use --target all; `roonctl skill targets` lists them",
        )
    return list(picked.values())


def _archived(target: Target) -> bool:
    return target.platform is not None and target.platform.archived


def every(targets: list[Target]) -> list[Target]:
    """What ``all`` means: each platform except archived ones, which are noted and named only."""
    for target in targets:
        if _archived(target):
            click.echo(f"skipped {target.name} (archived); name it to install", err=True)
    return [target for target in targets if not _archived(target)]


def by_path(targets: list[Target]) -> list[list[Target]]:
    """Group targets that resolve to the same file, in first-seen order."""
    groups: dict[Path, list[Target]] = {}
    for target in targets:
        groups.setdefault(target.path, []).append(target)
    return list(groups.values())


RENDER = {"skill": render_skill, "file": render_file, "block": render_block}


@dataclass(frozen=True)
class Installed:
    status: str  # absent | up-to-date | outdated | foreign
    version: str | None = None


def _read(path: Path) -> str | None:
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            # A skill file edited on Windows carries CRLF; normalise so the stamp,
            # block markers and the rendered comparison all see the same lines.
            return handle.read().replace("\r\n", "\n").replace("\r", "\n")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or "not valid UTF-8 text"
        raise UsageError(
            f"cannot read {path}: {reason}",
            hint="check the path and its permissions",
            code="skill_unreadable",
        ) from None


def _stamp_of(text: str, kind: str) -> str | None:
    """The version roonctl stamped, only where the renderers put it."""
    if kind == "skill":
        match = _FRONTMATTER.match(text)
        found = STAMP_PATTERN.search(match.group(2)) if match else None
        return found.group(1) if found else None
    found = _STAMP_LINE.match(text)
    return found.group(1) if found else None


def _block_span(text: str) -> tuple[int, int] | None:
    """Start and end of the managed block, or None. A half-written block is an error."""
    begins, ends = text.count(BEGIN), text.count(END)
    if begins == 0 and ends == 0:
        return None
    start = text.find(BEGIN)
    end = text.find(END, start) if start >= 0 else -1
    if begins == 1 and ends == 1 and end < 0:
        raise UsageError(
            f"the {END!r} marker comes before the {BEGIN!r} marker: the roonctl block is out of order",
            hint="delete the stray marker line or the whole block by hand, then install again",
            code="skill_block_damaged",
        )
    if begins != 1 or ends != 1:
        raise UsageError(
            f"the file has {begins} {BEGIN!r} and {ends} {END!r} markers, so the roonctl block is damaged",
            hint="delete the stray marker line or the whole block by hand, then install again",
            code="skill_block_damaged",
        )
    return start, end + len(END)


def inspect(target: Target) -> Installed:
    text = _read(target.path)
    if text is None:
        return Installed("absent")
    if target.kind == "block":
        span = _block_span(text)
        if span is None:
            return Installed("absent")
        block = text[span[0] : span[1]]
        version = _stamp_of(block.partition("\n")[2], "file")
        return Installed("up-to-date" if block == render_block(_newline(text)) else "outdated", version)
    version = _stamp_of(text, target.kind)
    if text != RENDER[target.kind]():
        return Installed("outdated", version) if version else Installed("foreign")
    companion = companion_path(target)
    if companion is not None and _read(companion) != render_reference():
        return Installed("outdated", version)
    return Installed("up-to-date", version)


def _write_atomic(path: Path, text: str) -> None:
    """Write beside the destination and rename over it: a failure leaves the old file."""
    real = path.resolve() if path.exists() else path
    temporary = None
    try:
        real.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=real.parent, prefix=".roonctl-skill-", suffix=".tmp")
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.chmod(temporary, stat.S_IMODE(real.stat().st_mode) if real.exists() else 0o644)
        os.replace(temporary, real)
        temporary = None
    except OSError as exc:
        raise UsageError(
            f"cannot write {path}: {exc.strerror or exc}",
            hint="check that the folder is writable, or choose another --target",
            code="skill_unwritable",
        ) from None
    finally:
        if temporary:
            with contextlib.suppress(OSError):
                os.unlink(temporary)


def install_one(target: Target, force: bool) -> str:
    """Write the skill for one target and say what happened: created, updated or unchanged."""
    existing = _read(target.path)
    reference = companion_path(target)
    existing_reference = _read(reference) if reference is not None else None
    new_reference: str | None = None
    if target.kind == "block":
        text = existing or ""
        newline = _newline(text)
        block = render_block(newline)
        span = _block_span(text)
        if span:
            new = text[: span[0]] + block + text[span[1] :]
        else:
            gap = "" if not text or text.endswith(newline * 2) else newline if text.endswith(newline) else newline * 2
            new = text + gap + block + newline
    else:
        new = RENDER[target.kind]()
        if existing is not None and existing != new and not _stamp_of(existing, target.kind) and not force:
            raise UsageError(
                f"{target.path} already exists and was not written by roonctl",
                hint="pass --force to overwrite it, or choose another --target",
                code="skill_foreign_file",
            )
        if reference is not None:
            new_reference = render_reference()
            if (
                existing_reference is not None
                and existing_reference != new_reference
                and not _stamp_of(existing_reference, "file")
                and not force
            ):
                raise UsageError(
                    f"{reference} already exists and was not written by roonctl",
                    hint="pass --force to overwrite it, or choose another --target",
                    code="skill_foreign_file",
                )
    if existing == new and existing_reference == new_reference:
        return "unchanged"
    _write_atomic(target.path, new)
    if reference is not None and new_reference is not None:
        _write_atomic(reference, new_reference)
    return "created" if existing is None else "updated"


@click.group()
def skill() -> None:
    """Show or install the portable agent skill."""


@skill.command(name="show")
@click.option("--reference", "show_reference", is_flag=True, help="Print the full reference instead of SKILL.md.")
@click.pass_obj
def skill_show(state: State, show_reference: bool) -> None:
    """Print the agent skill (SKILL.md), or the full reference with --reference."""
    text = reference_text() if show_reference else skill_text()
    path = reference_path() if show_reference else skill_path()
    if state.json_mode:
        emit(state, {"version": __version__, "path": str(path), "content": text})
    else:
        click.echo(text, nl=False)


@skill.command(name="path")
@click.pass_obj
def skill_path_command(state: State) -> None:
    """Print the bundled skill path."""
    payload = {"path": str(skill_path()), "version": __version__}
    emit(state, payload, lambda _d: payload["path"])


@skill.command(name="targets")
@click.pass_obj
def skill_targets(state: State) -> None:
    """Show every agent, where the skill goes and whether it is current."""
    targets = named_targets()
    rows: list[dict[str, object]] = []
    for target in targets:
        platform = target.platform
        assert platform is not None  # named_targets always attaches one
        installed = inspect(target)
        companion = companion_path(target)
        rows.append(
            {
                "target": target.name,
                "label": platform.label,
                "kind": target.kind,
                "path": str(target.path),
                "reference_path": str(companion) if companion is not None else None,
                "detected": target.detected,
                "status": installed.status,
                "installed_version": installed.version,
                "shares_path_with": [
                    other.name for other in targets if other.path == target.path and other is not target
                ],
                "env_vars": list(platform.env_vars),
                "docs": list(platform.docs),
                "docs_fetched": platform.fetched,
                "confidence": platform.confidence,
                "archived": platform.archived,
                "load_proven": platform.load_proven,
                "note": platform.note,
            }
        )
    payload = {"version": __version__, "fetched": FETCHED, "targets": rows}

    def human(data: Mapping[str, object]) -> str:
        lines = [f"{'TARGET':<15} {'KIND':<6} {'STATUS':<10} {'VERSION':<8} {'DETECTED':<8} PATH"]
        raw_rows = data.get("targets")
        rows = [row for row in raw_rows if isinstance(row, Mapping)] if isinstance(raw_rows, list) else []
        for row in rows:
            shared_with = row.get("shares_path_with")
            shared = (
                f"  (same file as {', '.join(str(name) for name in shared_with)})"
                if isinstance(shared_with, list) and shared_with
                else ""
            )
            lines.append(
                f"{row.get('target') or ''!s:<15} {row.get('kind') or ''!s:<6} "
                f"{row.get('status') or ''!s:<10} {row.get('installed_version') or '-'!s:<8} "
                f"{'yes' if row.get('detected') else 'no':<8} {row.get('path')}{shared}"
            )
            flags = (
                ([f"{row.get('confidence')} confidence"] if row.get("confidence") != "high" else [])
                + (["archived"] if row.get("archived") else [])
                + (["load-proven"] if row.get("load_proven") else [])
            )
            flag = f"  [{', '.join(flags)}]" if flags else ""
            docs = row.get("docs")
            first_doc = docs[0] if isinstance(docs, list) and docs else ""
            lines.append(f"{'':<15} {row.get('label')}: {first_doc}{flag}")
        lines.append(f"roonctl {__version__}; docs checked {FETCHED}. Install with --target NAME|all|detected.")
        return "\n".join(lines)

    emit(state, payload, human)


@skill.command(name="install")
@click.option(
    "--target",
    "targets",
    multiple=True,
    metavar="NAME|all|detected|PATH",
    help=f"{', '.join(IDS)}, all, detected, or a path (repeatable).",
)
@click.option("--force", is_flag=True, help="Overwrite a file roonctl did not write.")
@click.option("--dry-run", "dry_run", is_flag=True, help="Show what would be written.")
@click.pass_obj
def skill_install(state: State, targets: tuple[str, ...], force: bool, dry_run: bool) -> None:
    """Install the skill for one or more agents; idempotent."""
    requested = list(targets) or ["detected"]
    selected = resolve_targets(requested)
    results: list[dict[str, object]] = []
    errors: list[UsageError] = []
    for group in by_path(selected):
        head = group[0]
        row: dict[str, object] = {
            "target": head.name,
            "targets": [target.name for target in group],
            "kind": head.kind,
            "path": str(head.path),
        }
        if dry_run or state.dry_run:
            current = inspect(head)
            row.update(
                status="would_write" if current.status != "up-to-date" else "current",
                written=False,
                action="unchanged" if current.status == "up-to-date" else "would-write",
            )
        else:
            try:
                action = install_one(head, force)
            except UsageError as exc:
                errors.append(exc)
                row.update(status="failed", written=False, action="failed", error=exc.message)
                results.append(row)
                continue
            row.update(
                status="current" if action == "unchanged" else "written",
                written=action != "unchanged",
                action=action,
            )
            after = head.platform.after if head.platform else ""
            if after:
                row["next"] = after
        results.append(row)
    payload = {"version": __version__, "dry_run": dry_run or state.dry_run, "targets": results}
    emit(
        state,
        payload,
        lambda data: "\n".join(
            f"{row['action']:<12} {row['path']}"
            + (f"  ({', '.join(row['targets'])})" if len(row["targets"]) > 1 else "")
            for row in data["targets"]
        ),
    )
    if errors:
        if len(errors) == 1:
            raise errors[0]
        raise UsageError(
            "; ".join(error.message for error in errors),
            hint=errors[0].hint,
            code="skill_install_failed",
        )


from . import app  # noqa: E402

app.add_command(skill)
