"""Setup, diagnostics and introspection: discover, pair, status, config, commands, schema."""

from __future__ import annotations

import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import click

from .. import __version__
from ..config import ProfileConfig, Settings, remove_core, replace_core, save
from ..errors import AuthError, NotFoundError
from ..spec import COMMANDS, EXIT_CODES, CommandSpec
from . import State, emit

if TYPE_CHECKING:
    from ..moo import MooMessage

DEFAULT_PAIR_WAIT = 120.0


def _config_dict(settings: Settings) -> dict[str, object]:
    from ..tokens import TokenStore

    tokens = TokenStore(settings.tokens_path)
    return {
        "path": str(settings.path),
        "tokens_path": str(settings.tokens_path),
        "default_core": settings.default_core,
        "default_profile": settings.default_profile,
        "timeout": settings.timeout,
        "cores": [core.to_dict() for core in settings.cores.values()],
        "profiles": [profile.to_dict() for profile in settings.profiles.values()],
        "tokens": tokens.audit(),
    }


def _rows(data: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    """The object rows under a JSON array key, ignoring anything malformed."""
    value = data.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _human_config(data: Mapping[str, object]) -> str:
    lines = [f"config:   {data.get('path')}", f"tokens:   {data.get('tokens_path')}"]
    if data.get("default_core"):
        lines.append(f"default:  core {data['default_core']}")
    if data.get("default_profile"):
        lines.append(f"default:  profile {data['default_profile']}")
    cores = _rows(data, "cores")
    if cores:
        lines.append("cores:")
        lines.extend(f"  {core.get('name') or ''!s:<12} {core.get('host')}:{core.get('port')}" for core in cores)
    profiles = _rows(data, "profiles")
    if profiles:
        lines.append("profiles:")
        for profile in profiles:
            bits = [f"{key}={profile[key]}" for key in ("core", "zone", "output") if profile.get(key)]
            lines.append(f"  {profile.get('name') or ''!s:<12} {' '.join(bits) or '(no defaults)'}")
    return "\n".join(lines)


@click.command()
@click.option(
    "--wait",
    type=click.FloatRange(0.2, 60),
    default=1.5,
    show_default=True,
    help="Seconds to listen for replies.",
)
@click.option("--no-tailscale", is_flag=True, help="Do not read `tailscale status` or probe tailnet peers.")
@click.option("--no-tcp", is_flag=True, help="Skip the TCP 9330 fallback for hosts that did not answer SOOD.")
@click.pass_obj
def discover(state: State, wait: float, no_tailscale: bool, no_tcp: bool) -> None:
    """Find Roon Cores on every network this machine can reach."""
    from .. import discovery

    report = discovery.probe(wait, tailscale=not no_tailscale, tcp=not no_tcp)
    settings, changes = discovery.reconcile(state.settings, report.cores, write=not state.dry_run)
    state.settings = settings
    payload = report.to_dict() | {
        "count": len(report.cores),
        "updated": changes,
        "dry_run": state.dry_run,
    }
    emit(state, payload, _human_discover)


def _human_discover(data: Mapping[str, object]) -> str:
    from ..render import human_discover

    text = human_discover(data)
    updates = _rows(data, "updated")
    if updates:
        moved = ", ".join(f"{change.get('name')} to {change.get('new_host')}" for change in updates)
        text += f"\nupdated config: {moved}"
    return text


@click.command()
@click.option(
    "--wait",
    type=click.FloatRange(5, 600),
    default=DEFAULT_PAIR_WAIT,
    show_default=True,
    help="Seconds to wait for the Enable tap.",
)
@click.pass_obj
def pair(state: State, wait: float) -> None:
    """Register this machine with a Core; waits for the Enable tap in Roon."""
    from ..client import DISPLAY_NAME, RoonClient, probe_core
    from ..render import json_text

    core = state.core_config()
    tokens = state.tokens()
    info = probe_core(core.host, core.port, timeout=min(state.timeout, 10.0))
    core_id = str(info.get("core_id") or "")
    already = bool(core_id) and tokens.get(core_id) is not None
    if state.dry_run:
        message = "already paired; nothing would change" if already else "would register and wait for the Enable tap"
        emit(
            state,
            {
                "event": "would_pair",
                "paired": already,
                "dry_run": True,
                "core": {**core.to_dict(), "core_id": core_id, "display_name": info.get("display_name")},
                "extension": DISPLAY_NAME,
                "message": message,
            },
        )
        return
    seen: set[str] = set()

    def waiting_event(note: str) -> None:
        parts = {"event": "waiting", "core": core.to_dict(), "extension": DISPLAY_NAME, "message": note}
        click.echo(json_text(parts, stream=sys.stderr), err=True)

    def on_waiting(message: MooMessage) -> None:
        body = message.body if isinstance(message.body, Mapping) else {}
        text = body.get("message") if isinstance(body, Mapping) else None
        note = text if isinstance(text, str) and text else "waiting for the Enable tap in Roon"
        if note in seen:
            return
        seen.add(note)
        waiting_event(note)

    if state.json_mode:
        # An agent tails stderr for progress while the human taps Enable.
        waiting_event("waiting for the Enable tap in Roon")
    else:
        click.echo(
            f"In Roon: Settings > Extensions > {DISPLAY_NAME} > Enable (core {info.get('display_name', core.host)}).",
            err=True,
        )
    with RoonClient.connect(
        core.host,
        core.port,
        tokens=tokens,
        timeout=state.timeout,
        register_timeout=wait,
        on_waiting=on_waiting,
        allow_pairing=True,
    ) as client:
        session = client.session
    payload = {
        "event": "already_paired" if already else "paired",
        "paired": True,
        "core": session.to_dict(),
        "extension": DISPLAY_NAME,
        "token_path": str(tokens.path),
    }
    emit(state, payload, lambda _d: f"Paired with {session.display_name}. Token stored at {tokens.path}.")


@click.command()
@click.pass_obj
def status(state: State) -> None:
    """Show Core reachability, authorization, zone count and token hygiene."""
    from ..client import RoonClient, probe_core

    core = state.core_config()
    tokens = state.tokens()
    started = time.monotonic()
    info = probe_core(core.host, core.port, timeout=min(state.timeout, 10.0))
    latency_ms = int((time.monotonic() - started) * 1000)
    core_id = str(info.get("core_id") or "")
    authorized = False
    zones: int | None = None
    outputs: int | None = None
    error: str | None = None
    if core_id and tokens.get(core_id) is not None:
        try:
            with RoonClient.connect(core.host, core.port, tokens=tokens, timeout=state.timeout) as client:
                zones = len(client.zones())
                outputs = len(client.outputs())
            authorized = True
        except AuthError as exc:
            error = f"{exc.code}: {exc.message}"
    else:
        error = "auth_required: run `roonctl pair`"
    payload: dict[str, object] = {
        "core": {
            "core_id": core_id,
            "unique_id": core.unique_id,
            "display_name": info.get("display_name"),
            "display_version": info.get("display_version"),
            "host": core.host,
            "port": core.port,
        },
        "authorized": authorized,
        "zones": zones,
        "outputs": outputs,
        "latency_ms": latency_ms,
        "error": error,
        "config": str(state.settings.path),
        "tokens": tokens.audit(),
        "client_version": __version__,
        "auto_discovered": state.discovery is not None,
    }
    if state.discovery is not None:
        payload["discovery"] = {
            "hosts_scanned": state.discovery.hosts_scanned,
            "duration_ms": state.discovery.duration_ms,
            "interfaces": [interface.name for interface in state.discovery.interfaces],
            "tailscale_peers": len(state.discovery.tailscale_peers),
        }
    from ..render import human_status

    emit(state, payload, human_status)


@click.group()
def config() -> None:
    """Show or edit multi-Core and profile configuration."""


@config.command(name="show")
@click.pass_obj
def config_show(state: State) -> None:
    """Show the effective configuration (never tokens)."""
    emit(state, _config_dict(state.settings), _human_config)


@config.command(name="path")
@click.pass_obj
def config_path(state: State) -> None:
    """Print the config and token file paths."""
    payload = {"path": str(state.settings.path), "tokens_path": str(state.settings.tokens_path)}
    emit(state, payload, lambda _d: f"config: {payload['path']}\ntokens: {payload['tokens_path']}")


@config.command(name="init")
@click.pass_obj
def config_init(state: State) -> None:
    """Create an empty config file, refusing to overwrite one."""
    path = state.settings.path
    if path.exists():
        emit(state, {"created": False, "path": str(path)}, lambda _d: f"{path} already exists")
        return
    payload = {"created": True, "path": str(path), "dry_run": state.dry_run}
    if state.dry_run:
        emit(state, payload)
        return
    save(Settings(path=path))
    emit(state, payload, lambda _d: f"created {path}")


@click.group(name="core")
def config_core() -> None:
    """Manage named Cores."""


@config_core.command(name="list")
@click.pass_obj
def config_core_list(state: State) -> None:
    """List configured Cores."""
    emit(state, _config_dict(state.settings), _human_config)


@config_core.command(name="add")
@click.argument("name")
@click.option("--host", required=True, help="Hostname or IP.")
@click.option("--port", type=click.IntRange(1, 65535), default=9330, show_default=True)
@click.option("--unique-id", "unique_id", default=None, help="Roon's stable Core id (from `roonctl discover`).")
@click.option("--default", "make_default", is_flag=True, help="Make this the default Core.")
@click.pass_obj
def config_core_add(state: State, name: str, host: str, port: int, unique_id: str | None, make_default: bool) -> None:
    """Add or update a named Core."""
    from ..config import CoreConfig

    existing = state.settings.cores.get(name)
    pinned = unique_id or (existing.unique_id if existing else None)
    updated = replace_core(state.settings, CoreConfig(name=name, host=host, port=port, unique_id=pinned))
    if make_default:
        from dataclasses import replace as dataclass_replace

        updated = dataclass_replace(updated, default_core=name)
    if state.dry_run:
        emit(
            state,
            {
                "dry_run": True,
                "change": "core add",
                "core": {"name": name, "host": host, "port": port, "unique_id": pinned},
            },
        )
        return
    save(updated)
    emit(state, _config_dict(updated), _human_config)


@config_core.command(name="remove")
@click.argument("name")
@click.pass_obj
def config_core_remove(state: State, name: str) -> None:
    """Remove a named Core."""
    if state.dry_run:
        emit(state, {"dry_run": True, "change": "core remove", "core": name})
        return
    updated = remove_core(state.settings, name)
    save(updated)
    emit(state, _config_dict(updated), _human_config)


@config_core.command(name="use")
@click.argument("name")
@click.pass_obj
def config_core_use(state: State, name: str) -> None:
    """Make a Core the default."""
    if name not in state.settings.cores:
        raise NotFoundError("core_not_found", f"no Core named {name!r}", hint="roonctl config core list")
    if state.dry_run:
        emit(state, {"dry_run": True, "change": "core use", "core": name})
        return
    from dataclasses import replace as dataclass_replace

    updated = dataclass_replace(state.settings, default_core=name)
    save(updated)
    emit(state, _config_dict(updated), _human_config)


@click.group(name="profile")
def config_profile() -> None:
    """Manage named profiles of defaults."""


@config_profile.command(name="list")
@click.pass_obj
def config_profile_list(state: State) -> None:
    """List named profiles."""
    emit(state, _config_dict(state.settings), _human_config)


@config_profile.command(name="add")
@click.argument("name")
@click.option("--core", "core_name", default=None)
@click.option("--zone", default=None)
@click.option("--output", default=None)
@click.option("--volume-step", type=click.IntRange(1, 100), default=2, show_default=True)
@click.pass_obj
def config_profile_add(
    state: State,
    name: str,
    core_name: str | None,
    zone: str | None,
    output: str | None,
    volume_step: int,
) -> None:
    """Add or update a profile (a named set of defaults)."""
    if core_name is not None and core_name not in state.settings.cores:
        raise NotFoundError("core_not_found", f"no Core named {core_name!r}", hint="roonctl config core list")
    from dataclasses import replace as dataclass_replace

    profile = ProfileConfig(name=name, core=core_name, zone=zone, output=output, volume_step=volume_step)
    profiles = dict(state.settings.profiles)
    profiles[name] = profile
    if state.dry_run:
        emit(state, {"dry_run": True, "change": "profile add", "profile": profile.to_dict()})
        return
    updated = dataclass_replace(state.settings, profiles=profiles)
    save(updated)
    emit(state, _config_dict(updated), _human_config)


@config_profile.command(name="remove")
@click.argument("name")
@click.pass_obj
def config_profile_remove(state: State, name: str) -> None:
    """Remove a profile."""
    if name not in state.settings.profiles:
        raise NotFoundError("profile_not_found", f"no profile named {name!r}", hint="roonctl config profile list")
    if state.dry_run:
        emit(state, {"dry_run": True, "change": "profile remove", "profile": name})
        return
    from dataclasses import replace as dataclass_replace

    profiles = dict(state.settings.profiles)
    del profiles[name]
    updated = dataclass_replace(state.settings, profiles=profiles)
    if updated.default_profile == name:
        updated = dataclass_replace(updated, default_profile=None)
    save(updated)
    emit(state, _config_dict(updated), _human_config)


@config_profile.command(name="use")
@click.argument("name")
@click.pass_obj
def config_profile_use(state: State, name: str) -> None:
    """Make a profile the default."""
    if name not in state.settings.profiles:
        raise NotFoundError("profile_not_found", f"no profile named {name!r}", hint="roonctl config profile list")
    if state.dry_run:
        emit(state, {"dry_run": True, "change": "profile use", "profile": name})
        return
    from dataclasses import replace as dataclass_replace

    updated = dataclass_replace(state.settings, default_profile=name)
    save(updated)
    emit(state, _config_dict(updated), _human_config)


def _param_row(param: click.Parameter) -> dict[str, object]:
    default = param.default
    if isinstance(default, Path):
        default = str(default)
    if callable(default):
        default = None
    if isinstance(default, tuple):
        default = list(default)
    if not isinstance(default, (str, int, float, bool, list, dict)) and default is not None:
        default = str(default)
    type_name = getattr(param.type, "name", type(param.type).__name__)
    choices = list(param.type.choices) if isinstance(param.type, click.Choice) else None
    return {
        "name": param.name,
        "opts": list(param.opts) + list(param.secondary_opts),
        "type": type_name,
        "required": bool(param.required),
        "default": default,
        "multiple": bool(getattr(param, "multiple", False)),
        "nargs": int(getattr(param, "nargs", 1) or 1),
        "choices": choices,
        "help": getattr(param, "help", None),
    }


def _command_rows(group: click.Group, prefix: str = "") -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for name, command in group.commands.items():
        path = f"{prefix}{name}"
        spec: CommandSpec | None = COMMANDS.get(path)
        row: dict[str, object] = {
            "path": path,
            "name": name,
            "kind": "group" if isinstance(command, click.Group) else "command",
            "summary": spec.summary if spec else command.get_short_help_str(limit=200),
            "changes_state": bool(spec.changes_state) if spec else False,
            "dry_run": bool(spec.dry_run) if spec else False,
            "output": spec.output if spec else None,
            "examples": list(spec.examples) if spec else [],
            "params": [_param_row(param) for param in command.params if param.name != "help"],
        }
        rows.append(row)
        if isinstance(command, click.Group):
            rows.extend(_command_rows(command, prefix=f"{path} "))
    return rows


@click.command()
@click.pass_obj
def commands(state: State) -> None:
    """Machine-readable command tree, exit codes and output schema names."""
    from ..schemas import SCHEMAS

    payload = {
        "client_version": __version__,
        "commands": _command_rows(app_for_rows()),
        "exit_codes": list(EXIT_CODES),
        "schemas": sorted(SCHEMAS),
    }
    emit(state, payload)


def app_for_rows() -> click.Group:
    from . import app

    return app


@click.command()
@click.argument("name", required=False)
@click.option("--command", "command_path", default=None, help="Look up the schema a command emits.")
@click.pass_obj
def schema(state: State, name: str | None, command_path: str | None) -> None:
    """Print the JSON Schema for a command's output."""
    from ..schemas import SCHEMAS

    if command_path is not None:
        spec = COMMANDS.get(command_path)
        if spec is None:
            raise NotFoundError(
                "command_not_found",
                f"no command {command_path!r}",
                hint="run `roonctl commands --json`",
            )
        name = spec.output
    if name is None:
        emit(state, {"schemas": sorted(SCHEMAS)})
        return
    if name not in SCHEMAS:
        raise NotFoundError(
            "schema_not_found",
            f"no schema named {name!r}",
            hint=f"known: {', '.join(sorted(SCHEMAS))}",
        )
    emit(state, {"name": name, "schema": SCHEMAS[name]})


from . import app  # noqa: E402

app.add_command(discover)
app.add_command(pair)
app.add_command(status)
app.add_command(config)
config.add_command(config_show)
config.add_command(config_path)
config.add_command(config_init)
config.add_command(config_core)
config.add_command(config_profile)
config_core.add_command(config_core_list)
config_core.add_command(config_core_add)
config_core.add_command(config_core_remove)
config_core.add_command(config_core_use)
config_profile.add_command(config_profile_list)
config_profile.add_command(config_profile_add)
config_profile.add_command(config_profile_remove)
config_profile.add_command(config_profile_use)
app.add_command(commands)
app.add_command(schema)
