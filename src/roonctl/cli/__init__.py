"""The command line: one process, one connection, one answer.

Global options are accepted before or after the subcommand (``roonctl zones --json``
works). Output is JSON when stdout is not a TTY, or when ``--json`` is passed;
``--human`` forces the table view. Failures are ``{"error": {...}}`` on stderr with a
stable exit code, never a traceback unless ``--verbose`` is set.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import sys
from collections.abc import Callable, Iterable, Iterator, MutableMapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import click

from .. import __version__
from ..config import load
from ..errors import AuthError, ConnectError, ExitCode, RoonctlError, UsageError
from ..render import json_text, safe, stream_text

if TYPE_CHECKING:
    from ..client import RoonClient
    from ..config import CoreConfig, ProfileConfig, Settings
    from ..discovery import Discovery
    from ..models import Output, Zone
    from ..resolve import ResolvedZone
    from ..tokens import TokenStore

JSON_ENV_TRUE = {"1", "true", "yes", "on"}
JSON_ENV_FALSE = {"0", "false", "no", "off"}

GLOBAL_VALUE_OPTIONS = {"--config", "--core", "--host", "--port", "--profile", "--timeout", "--zone"}
GLOBAL_FLAGS = {"--json", "--human", "--compact", "--terse", "--dry-run", "--verbose", "--version"}

# The module under ``roonctl.cli`` that registers each top-level command. A command
# module is imported only when one of its commands runs, or when the whole tree is
# needed (help, ``roonctl commands``, the generated docs), so an offline command
# never pays for websocket-client or discovery and ``zones`` never imports play-all.
LAZY_COMMANDS: dict[str, str] = {
    # admin
    "discover": "admin",
    "pair": "admin",
    "status": "admin",
    "config": "admin",
    "commands": "admin",
    "schema": "admin",
    # read
    "zones": "read",
    "outputs": "read",
    "now": "read",
    "queue": "read",
    "browse": "read",
    "search": "read",
    "albums": "read",
    "artists": "read",
    "tracks": "read",
    "genres": "read",
    "composers": "read",
    "playlists": "read",
    "internet-radio": "read",
    # control
    "play": "control",
    "play-radio": "control",
    "action": "control",
    "seek": "control",
    "shuffle": "control",
    "loop": "control",
    "auto-radio": "control",
    "volume": "control",
    "mute": "control",
    "group": "control",
    "ungroup": "control",
    "transfer": "control",
    "play-from-here": "control",
    "pause-all": "control",
    "pause": "control",
    "resume": "control",
    "playpause": "control",
    "stop": "control",
    "next": "control",
    "previous": "control",
    "standby": "control",
    "toggle-standby": "control",
    "convenience-switch": "control",
    # playall, live, media, skill
    "play-all": "playall",
    "watch": "live",
    "art": "media",
    "image": "media",
    "skill": "skillcmd",
    # library reads
    "stats": "library",
    "radio-now": "library",
}
LAZY_MODULES: tuple[str, ...] = (
    "admin",
    "control",
    "live",
    "media",
    "playall",
    "read",
    "skillcmd",
    "library",
)


class _LazyCommands(MutableMapping[str, click.Command]):
    """The root group's command table, filled from command modules on demand.

    Looking up one command imports only the module that registers it; iterating the
    table (``--help``, ``commands``, the docs generator) loads every module so the
    full tree stays complete.
    """

    def __init__(self) -> None:
        self._commands: dict[str, click.Command] = {}
        self._loaded: set[str] = set()

    def _load(self, module: str) -> None:
        if module in self._loaded:
            return
        self._loaded.add(module)
        importlib.import_module(f"{__package__}.{module}")

    def _load_all(self) -> None:
        for module in LAZY_MODULES:
            self._load(module)

    def __getitem__(self, key: str) -> click.Command:
        module = LAZY_COMMANDS.get(key)
        if module is not None:
            self._load(module)
        return self._commands[key]

    def __setitem__(self, key: str, value: click.Command) -> None:
        self._commands[key] = value

    def __delitem__(self, key: str) -> None:
        del self._commands[key]

    def __iter__(self) -> Iterator[str]:
        self._load_all()
        # Commands come out in module order, then registration order within the module,
        # however the first lookups - or a direct module import - happened, so
        # ``commands --json`` and ``--help`` are reproducible from one process to the next.
        positions = {name: index for index, name in enumerate(self._commands)}
        ranks = {module: index for index, module in enumerate(LAZY_MODULES)}
        return iter(
            sorted(
                self._commands,
                key=lambda key: (ranks.get(LAZY_COMMANDS.get(key, ""), len(LAZY_MODULES)), positions[key]),
            )
        )

    def __len__(self) -> int:
        self._load_all()
        return len(self._commands)


def _env_bool(name: str, default: bool | None = None) -> bool | None:
    raw = os.environ.get(name, "").strip().lower()
    if raw in JSON_ENV_TRUE:
        return True
    if raw in JSON_ENV_FALSE:
        return False
    return default


def _subcommand_option_names(root: click.Group, args: Sequence[str]) -> set[str]:
    """Option strings declared by the subcommand path, not by the root."""
    names: set[str] = set()
    command: click.Command = root
    for token in args:
        if token == "--":
            break
        if token.startswith("-"):
            continue
        candidate = command.commands.get(token) if isinstance(command, click.Group) else None
        if candidate is None:
            continue
        command = candidate
        for param in command.params:
            names.update(param.opts)
            names.update(param.secondary_opts)
    return names


def hoist_global_options(args: Sequence[str], *, local: set[str] | None = None) -> list[str]:
    """Move global options ahead of the subcommand so either position works.

    An option the subcommand declares itself (``config core add --host``) stays put.
    """
    local = local or set()
    head: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--":
            rest.extend(args[index:])
            break
        name = token.split("=", 1)[0]
        if name in GLOBAL_VALUE_OPTIONS and name not in local:
            head.append(token)
            if "=" not in token and index + 1 < len(args):
                head.append(args[index + 1])
                index += 2
                continue
            index += 1
            continue
        if (name in GLOBAL_FLAGS or (token.startswith("-") and token in {"-V"})) and name not in local:
            head.append(token)
            index += 1
            continue
        rest.append(token)
        index += 1
    return head + rest


class RoonGroup(click.Group):
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        local = _subcommand_option_names(self, args)
        return super().parse_args(ctx, hoist_global_options(args, local=local))


@dataclass
class State:
    settings: Settings
    core: str | None = None
    host: str | None = None
    port: int | None = None
    profile_name: str | None = None
    zone_query: str | None = None
    timeout: float = 10.0
    json_mode: bool = True
    compact: bool = False
    terse: bool = False
    dry_run: bool = False
    verbose: bool = False
    discovery: Discovery | None = None
    _client: RoonClient | None = field(default=None, repr=False)

    @property
    def profile(self) -> ProfileConfig | None:
        return self.settings.profile(self.profile_name)

    def core_config(self) -> CoreConfig:
        from .. import discovery

        try:
            return self.settings.resolve_core(
                self.core,
                host=self.host,
                port=self.port,
                profile_name=self.profile_name,
            )
        except UsageError as exc:
            if exc.code != "core_required":
                raise
            # First run with no Core configured: find one, remember it, use it. A dry
            # run resolves the same Core but writes nothing, so a preview can never
            # create config.toml behind the caller's back.
            core, self.settings, self.discovery = discovery.auto_configure(
                self.settings, timeout=min(self.timeout, 2.0), save_it=not self.dry_run
            )
            if self.verbose:
                click.echo(f"roonctl: discovered {core.name} at {core.host}:{core.port}", err=True)
            return core

    def tokens(self) -> TokenStore:
        from ..tokens import TokenStore

        return TokenStore(self.settings.tokens_path)

    def client(self, *, timeout: float | None = None, deadline: float | None = None) -> RoonClient:
        if self._client is None:
            from ..client import RoonClient

            core = self.core_config()
            tokens = self.tokens()
            if core.unique_id and tokens.get(core.unique_id) is None:
                raise AuthError(
                    f"the Roon Core at {core.host}:{core.port} is not paired with roonctl",
                    hint="run `roonctl pair`; then tap Enable for roonctl in Roon > Settings > Extensions",
                    details={"core": core.to_dict()},
                )
            if self.verbose:
                click.echo(f"roonctl: connecting to {core.host}:{core.port}", err=True)
            try:
                self._client = RoonClient.connect(
                    core.host,
                    core.port,
                    tokens=tokens,
                    timeout=timeout if timeout is not None else self.timeout,
                    deadline=deadline,
                )
            except ConnectError:
                if not core.unique_id or self.host or os.environ.get("ROONCTL_HOST", "").strip():
                    raise
                # The remembered address stopped answering: look the Core up by its unique id.
                from .. import discovery

                report = discovery.probe(timeout=min(self.timeout, 2.0))
                found = next((item for item in report.cores if item.unique_id == core.unique_id), None)
                if found is None or (found.host == core.host and found.port == core.port):
                    raise
                if self.verbose:
                    click.echo(f"roonctl: {core.name} moved to {found.host}:{found.port}", err=True)
                self.settings = discovery.rebind_core(self.settings, core.name, found)
                self.discovery = report
                self._client = RoonClient.connect(
                    found.host,
                    found.port,
                    tokens=tokens,
                    timeout=timeout if timeout is not None else self.timeout,
                    deadline=deadline,
                    expected_core_id=core.unique_id,
                )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def zone(self, client: RoonClient) -> tuple[ResolvedZone, list[Output]]:
        from ..resolve import default_zone

        zones = client.zones()
        outputs = client.outputs()
        profile = self.profile
        return default_zone(zones, self.zone_query, profile.zone if profile else None), outputs

    def optional_zone(self, client: RoonClient) -> ResolvedZone | None:
        from ..resolve import ResolvedZone, resolve_zone

        zones = client.zones()
        profile = self.profile
        chosen = self.zone_query or os.environ.get("ROONCTL_ZONE", "").strip() or (profile.zone if profile else None)
        if chosen:
            return resolve_zone(zones, chosen)
        if len(zones) == 1:
            return ResolvedZone(zones[0], "only_zone")
        return None


def emit(state: State, data: object, human: Callable[..., str] | str | None = None) -> None:
    if state.json_mode:
        click.echo(json_text(data, indent=None if state.compact else 2, compact=state.compact, terse=state.terse))
        return
    if callable(human):
        click.echo(stream_text(safe(human(data))))
    elif human is not None:
        click.echo(stream_text(safe(human)))
    else:
        click.echo(json_text(data, indent=None if state.compact else 2, compact=state.compact, terse=state.terse))


def error_payload(error: RoonctlError) -> dict[str, object]:
    return {"error": error.to_dict()}


def emit_error(error: RoonctlError, *, json_mode: bool, compact: bool = False, terse: bool = False) -> None:
    if json_mode:
        click.echo(json_text(error_payload(error), stream=sys.stderr, compact=compact, terse=terse), err=True)
        return
    click.echo(f"roonctl: {error.code}: {error.message}", err=True)
    if error.hint:
        click.echo(f"  hint: {error.hint}", err=True)


def _json_mode_for_parse_failure(argv: Sequence[str]) -> bool:
    if "--json" in argv:
        return True
    if "--human" in argv:
        return False
    env = _env_bool("ROONCTL_JSON")
    if env is not None:
        return env
    return not sys.stdout.isatty()


@click.group(cls=RoonGroup, invoke_without_command=True, context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Config file (default: XDG).",
)
@click.option("--core", default=None, help="Named Core from config.")
@click.option("--host", default=None, help="Core host or IP; bypasses config.")
@click.option("--port", type=int, default=None, help="Core WebSocket port (default 9330).")
@click.option("--profile", "profile_name", default=None, help="Named profile of defaults.")
@click.option("--zone", "zone_query", default=None, help="Default zone name or id for this call.")
@click.option("--timeout", type=float, default=None, help="Reply timeout in seconds.")
@click.option("--json", "json_mode", flag_value=True, default=None, help="Force JSON output.")
@click.option("--human", "json_mode", flag_value=False, help="Force the human view.")
@click.option("--compact", is_flag=True, default=False, help="One-line JSON with no spaces between tokens.")
@click.option("--terse", is_flag=True, default=False, help="Drop null and empty fields from JSON.")
@click.option("--dry-run", is_flag=True, default=False, help="Show what a state-changing command would do.")
@click.option("--verbose", is_flag=True, default=False, help="Log connection details to stderr.")
@click.version_option(__version__, "-V", "--version", prog_name="roonctl")
@click.pass_context
def app(
    ctx: click.Context,
    config_path: Path | None,
    core: str | None,
    host: str | None,
    port: int | None,
    profile_name: str | None,
    zone_query: str | None,
    timeout: float | None,
    json_mode: bool | None,
    compact: bool,
    terse: bool,
    dry_run: bool,
    verbose: bool,
) -> None:
    """Control Roon from the command line, for people and agents.

    \b
    Quick start:
      roonctl discover
      roonctl pair
      roonctl zones

    \b
    If discovery finds no Core, or finds several, pass the Core's host and name it:
      roonctl config core add main --host 192.0.2.10
      roonctl pair --core main

    \b
    Output:
      JSON by default when stdout is not a TTY. Errors go to stderr as
      {"error": {"code", "message", "exit_code", "hint", "details"}}.
      Exit codes: 0 ok, 2 usage, 3 connect, 4 auth, 5 not found,
      6 ambiguous, 7 unsupported, 8 timeout, 9 refused, 10 protocol.
    """
    settings = load(config_path)
    env_timeout = os.environ.get("ROONCTL_TIMEOUT", "").strip()
    effective_timeout = timeout if timeout is not None else settings.timeout
    if timeout is None and env_timeout:
        try:
            effective_timeout = float(env_timeout)
        except ValueError as exc:
            raise UsageError(f"ROONCTL_TIMEOUT is not a number: {env_timeout!r}") from exc
    if effective_timeout <= 0:
        raise UsageError("--timeout must be positive")
    if json_mode is None:
        env_json = _env_bool("ROONCTL_JSON")
        json_mode = env_json if env_json is not None else not sys.stdout.isatty()
    state = State(
        settings=settings,
        core=core,
        host=host,
        port=port,
        profile_name=profile_name,
        zone_query=zone_query,
        timeout=effective_timeout,
        json_mode=json_mode,
        compact=compact,
        terse=terse,
        dry_run=dry_run,
        verbose=verbose,
    )
    ctx.obj = state
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())
    ctx.call_on_close(state.close)


# The commands live in modules imported on first use; see ``_LazyCommands``.
app.commands = _LazyCommands()


def run() -> None:
    """Console-script entry point: never let a traceback be the user interface."""
    argv = sys.argv[1:]
    json_mode = _json_mode_for_parse_failure(argv)
    compact = "--compact" in argv
    terse = "--terse" in argv
    try:
        result = app.main(args=argv, prog_name="roonctl", standalone_mode=False)
        code = int(result) if isinstance(result, int) else 0
    except click.exceptions.Exit as exc:
        code = int(exc.exit_code)
    except click.UsageError as exc:
        error = UsageError(exc.format_message())
        emit_error(error, json_mode=json_mode, compact=compact, terse=terse)
        code = int(ExitCode.USAGE)
    except click.ClickException as exc:
        error = UsageError(exc.format_message())
        emit_error(error, json_mode=json_mode, compact=compact, terse=terse)
        code = int(ExitCode.USAGE)
    except RoonctlError as exc:
        emit_error(exc, json_mode=json_mode, compact=compact, terse=terse)
        code = int(exc.exit_code)
    except BrokenPipeError:
        code = int(ExitCode.OK)
    except KeyboardInterrupt:
        code = 130
    except Exception as exc:  # last resort: a stable code, plus detail in verbose mode
        internal = RoonctlError("internal_error", f"{type(exc).__name__}: {exc}", ExitCode.ERROR)
        emit_error(internal, json_mode=json_mode, compact=compact, terse=terse)
        if "--verbose" in argv:
            import traceback

            traceback.print_exc()
        code = int(ExitCode.ERROR)
    finally:
        with contextlib.suppress(BrokenPipeError):
            sys.stdout.flush()
    sys.exit(code)


def zone_view(zone: Zone, outputs: Sequence[Output]) -> dict[str, object]:
    """The raw zone plus a computed volume_percent on each output."""
    from ..resolve import outputs_for_zone
    from ..volume import volume_percent

    payload: dict[str, object] = dict(zone)
    enriched: list[dict[str, object]] = []
    for output in outputs_for_zone(zone, outputs):
        item = dict(output)
        percent = volume_percent(output)
        if percent is not None:
            item["volume_percent"] = percent
        enriched.append(item)
    payload["outputs"] = enriched
    return payload


def zones_view(zones: Iterable[Zone], outputs: Sequence[Output]) -> list[dict[str, object]]:
    return [zone_view(zone, outputs) for zone in zones]


def action_payload(command: str, state: State, zone: ResolvedZone, **target: object) -> dict[str, object]:
    return {"command": command, "dry_run": state.dry_run, "zone": zone.to_dict(), "target": target}


__all__ = [
    "State",
    "action_payload",
    "app",
    "emit",
    "emit_error",
    "run",
    "zone_view",
    "zones_view",
]
