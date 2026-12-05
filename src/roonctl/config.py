"""XDG configuration, multi-Core and named profiles.

Only connection data lives here. Tokens are separate (mode 600) so a config file can
be committed, shared or screen-shared without leaking control of the Core.

Precedence for every value is: command-line flag, environment variable, profile,
then the file's default. Profiles are named sets of defaults (Core, zone, output,
volume step), not Roon user profiles: the Extension API cannot switch those.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from .errors import NotFoundError, UsageError

DEFAULT_PORT = 9330
DEFAULT_TIMEOUT = 10.0
_TOP_LEVEL = {"default_core", "default_profile", "timeout", "core", "profile"}
_CORE_KEYS = {"host", "port", "unique_id"}
_PROFILE_KEYS = {"core", "zone", "output", "volume_step"}


def config_home() -> Path:
    """XDG config directory for roonctl."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "roonctl"


def default_config_path() -> Path:
    override = os.environ.get("ROONCTL_CONFIG", "").strip()
    return Path(override).expanduser() if override else config_home() / "config.toml"


def tokens_path_for(config_path: Path) -> Path:
    override = os.environ.get("ROONCTL_TOKENS", "").strip()
    return Path(override).expanduser() if override else config_path.with_name("tokens.json")


@dataclass(frozen=True)
class CoreConfig:
    name: str
    host: str
    port: int = DEFAULT_PORT
    # Roon's stable Core id, learned from discovery; lets roonctl follow an address change.
    unique_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"name": self.name, "host": self.host, "port": self.port}
        if self.unique_id:
            payload["unique_id"] = self.unique_id
        return payload


@dataclass(frozen=True)
class ProfileConfig:
    name: str
    core: str | None = None
    zone: str | None = None
    output: str | None = None
    volume_step: int = 2

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"name": self.name, "volume_step": self.volume_step}
        for key in ("core", "zone", "output"):
            value = getattr(self, key)
            if value is not None:
                payload[key] = value
        return payload


@dataclass(frozen=True)
class Settings:
    path: Path
    default_core: str | None = None
    default_profile: str | None = None
    timeout: float = DEFAULT_TIMEOUT
    cores: dict[str, CoreConfig] = field(default_factory=dict)
    profiles: dict[str, ProfileConfig] = field(default_factory=dict)

    # -- lookups ------------------------------------------------------------

    @property
    def tokens_path(self) -> Path:
        return tokens_path_for(self.path)

    def profile(self, name: str | None) -> ProfileConfig | None:
        selected = name or os.environ.get("ROONCTL_PROFILE") or self.default_profile
        if not selected:
            return None
        profile = self.profiles.get(selected)
        if profile is None:
            raise NotFoundError(
                "profile_not_found",
                f"no profile named {selected!r} in {self.path}",
                hint=(
                    f"available profiles: {', '.join(sorted(self.profiles)) or 'none'}; "
                    "add one with `roonctl config profile add`"
                ),
                details={"profile": selected, "available": sorted(self.profiles)},
            )
        return profile

    def resolve_core(
        self,
        name: str | None = None,
        *,
        host: str | None = None,
        port: int | None = None,
        profile_name: str | None = None,
    ) -> CoreConfig:
        profile = self.profile(profile_name)
        env_host = os.environ.get("ROONCTL_HOST", "").strip() or None
        env_port = os.environ.get("ROONCTL_PORT", "").strip()
        chosen_host = host or env_host
        chosen_port = port
        if chosen_port is not None and not 0 < chosen_port < 65536:
            raise UsageError(f"port out of range: {chosen_port}")
        if chosen_port is None and env_port:
            try:
                chosen_port = int(env_port)
            except ValueError as exc:
                raise UsageError(f"ROONCTL_PORT is not an integer: {env_port!r}") from exc
        if chosen_host:
            return CoreConfig(name=name or "cli", host=chosen_host, port=chosen_port or DEFAULT_PORT)

        selected = (
            name
            or os.environ.get("ROONCTL_CORE", "").strip()
            or (profile.core if profile else None)
            or self.default_core
        )
        if selected is None and len(self.cores) == 1:
            selected = next(iter(self.cores))
        if selected is None:
            raise UsageError(
                "no Roon Core selected",
                hint=("run `roonctl discover`, then `roonctl config core add NAME --host HOST`; or pass --host"),
                code="core_required",
            )
        core = self.cores.get(selected)
        if core is None:
            raise NotFoundError(
                "core_not_found",
                f"no Core named {selected!r} in {self.path}",
                hint=f"available Cores: {', '.join(sorted(self.cores)) or 'none'}",
                details={"core": selected, "available": sorted(self.cores)},
            )
        return replace(core, port=chosen_port or core.port) if chosen_port else core


def _expect_mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise UsageError(f"{what} must be a TOML table")
    return value


def _check_keys(mapping: Mapping[str, object], allowed: set[str], what: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise UsageError(
            f"unknown key(s) in {what}: {', '.join(unknown)}",
            hint=f"allowed keys: {', '.join(sorted(allowed))}",
        )


def _load_core(name: str, value: object) -> CoreConfig:
    table = _expect_mapping(value, f"[core.{name}]")
    _check_keys(table, _CORE_KEYS, f"[core.{name}]")
    host = table.get("host")
    if not isinstance(host, str) or not host.strip():
        raise UsageError(f"[core.{name}] needs a non-empty host", code="config_invalid")
    port = table.get("port", DEFAULT_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise UsageError(f"[core.{name}] port must be an integer from 1 to 65535", code="config_invalid")
    unique_id = table.get("unique_id")
    if unique_id is not None and (not isinstance(unique_id, str) or not unique_id.strip()):
        raise UsageError(f"[core.{name}] unique_id must be a non-empty string", code="config_invalid")
    return CoreConfig(name=name, host=host.strip(), port=port, unique_id=unique_id.strip() if unique_id else None)


def load(path: Path | None = None) -> Settings:
    """Read the config file. A missing file is an empty configuration, not an error."""
    target = path or default_config_path()
    if not target.exists():
        return Settings(path=target)
    try:
        raw = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UsageError(f"cannot read {target}: {exc}", code="config_invalid") from exc
    if not isinstance(raw, dict):
        raise UsageError(f"{target} must contain a TOML table", code="config_invalid")
    _check_keys(raw, _TOP_LEVEL, "the config file")

    cores = {name: _load_core(name, value) for name, value in _expect_mapping(raw.get("core", {}), "[core]").items()}

    profiles: dict[str, ProfileConfig] = {}
    for name, value in _expect_mapping(raw.get("profile", {}), "[profile]").items():
        table = _expect_mapping(value, f"[profile.{name}]")
        _check_keys(table, _PROFILE_KEYS, f"[profile.{name}]")
        core_name = table.get("core")
        if core_name is not None and core_name not in cores:
            raise UsageError(f"[profile.{name}] names unknown Core {core_name!r}", code="config_invalid")
        zone = table.get("zone")
        output = table.get("output")
        step = table.get("volume_step", 2)
        if not isinstance(step, int) or isinstance(step, bool) or step < 1:
            raise UsageError(f"[profile.{name}] volume_step must be a positive integer", code="config_invalid")
        profiles[name] = ProfileConfig(
            name=name,
            core=core_name if isinstance(core_name, str) else None,
            zone=zone if isinstance(zone, str) and zone else None,
            output=output if isinstance(output, str) and output else None,
            volume_step=step,
        )

    default_core = raw.get("default_core")
    if default_core is not None and default_core not in cores:
        raise UsageError(f"default_core names unknown Core {default_core!r}", code="config_invalid")
    default_profile = raw.get("default_profile")
    if default_profile is not None and default_profile not in profiles:
        raise UsageError(f"default_profile names unknown profile {default_profile!r}", code="config_invalid")
    timeout = raw.get("timeout", DEFAULT_TIMEOUT)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise UsageError("timeout must be a positive number of seconds", code="config_invalid")

    return Settings(
        path=target,
        default_core=default_core,
        default_profile=default_profile,
        timeout=float(timeout),
        cores=cores,
        profiles=profiles,
    )


def _toml_string(value: str) -> str:
    # JSON string syntax is a strict subset of TOML basic-string syntax for these values.
    return json.dumps(value, ensure_ascii=False)


def _toml_key(name: str) -> str:
    """Quote a table key when it is not a bare TOML key (spaces, dots, unicode)."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return name
    return _toml_string(name)


def dumps(settings: Settings) -> str:
    """Serialise the documented subset of TOML that roonctl owns."""
    lines = [
        "# roonctl configuration. Tokens live in a separate 0600 file next to this one.",
        "# Every command accepts --core/--host/--port, so this file is a convenience.",
        "",
    ]
    if settings.default_core:
        lines.append(f"default_core = {_toml_string(settings.default_core)}")
    if settings.default_profile:
        lines.append(f"default_profile = {_toml_string(settings.default_profile)}")
    lines.append(f"timeout = {settings.timeout:g}")
    lines.append("")
    for name in sorted(settings.cores):
        core = settings.cores[name]
        lines.append(f"[core.{_toml_key(name)}]")
        lines.append(f"host = {_toml_string(core.host)}")
        lines.append(f"port = {core.port}")
        if core.unique_id:
            lines.append(f"unique_id = {_toml_string(core.unique_id)}")
        lines.append("")
    for name in sorted(settings.profiles):
        profile = settings.profiles[name]
        lines.append(f"[profile.{_toml_key(name)}]")
        if profile.core:
            lines.append(f"core = {_toml_string(profile.core)}")
        if profile.zone:
            lines.append(f"zone = {_toml_string(profile.zone)}")
        if profile.output:
            lines.append(f"output = {_toml_string(profile.output)}")
        lines.append(f"volume_step = {profile.volume_step}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def save(settings: Settings, path: Path | None = None) -> Path:
    """Atomically write the config with owner-only directory permissions."""
    target = path or settings.path
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    text = dumps(settings)
    _atomic_write(target, text.encode("utf-8"), mode=0o600)
    return target


def _atomic_write(target: Path, payload: bytes, *, mode: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def replace_core(settings: Settings, core: CoreConfig) -> Settings:
    cores = dict(settings.cores)
    cores[core.name] = core
    default = settings.default_core or core.name
    return replace(settings, cores=cores, default_core=default)


def remove_core(settings: Settings, name: str) -> Settings:
    if name not in settings.cores:
        raise NotFoundError("core_not_found", f"no Core named {name!r}", hint="roonctl config show")
    cores = dict(settings.cores)
    del cores[name]
    profiles = {
        key: replace(value, core=None) if value.core == name else value for key, value in settings.profiles.items()
    }
    default = None if settings.default_core == name else settings.default_core
    return replace(settings, cores=cores, profiles=profiles, default_core=default)
