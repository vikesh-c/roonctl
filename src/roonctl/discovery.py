"""Zero-config discovery: every up interface, a unicast fallback, and Tailscale peers.

SOOD multicast and broadcast only work when the Core and the client share a network and
that network passes the packets. Containers, VLANs, VPNs and WSL often do not. This
module therefore runs three bounded phases:

1. a SOOD query on every up IPv4 interface (multicast plus that interface's broadcast);
2. a unicast SOOD query to the hosts of each local /24 (or the interface's own subnet
   when it is narrower than /24) and to every Tailscale peer;
3. for hosts that did not answer SOOD, a TCP check of port 9330, followed by the
   read-only ``registry:1/info`` request that identifies a Roon Core.

Only ports 9003 (UDP) and 9330 (TCP) are touched. The sweep is capped, rate-limited and
completes in a few seconds. A Core on a network with no route from this machine cannot
be found by any client; pass ``--host`` in that case.
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import ipaddress
import json
import os
import shutil
import socket
import struct
import subprocess
import time
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

from .client import probe_core
from .config import CoreConfig, Settings, replace_core, save
from .errors import AmbiguousError, ConnectError, NotFoundError
from .sood import ROON_WS_PORT, SOOD_PORT, CoreAnnouncement
from .sood import discover as sood_discover

MAX_PROBE_HOSTS = 256
UDP_WAIT = 1.5
TCP_TIMEOUT = 0.15
TCP_WORKERS = 96
TAILSCALE_TIMEOUT = 2.0

# Container bridges are numerous on a developer machine and a sweep of every one of
# them can cost seconds on WSL, where each send crosses into the Windows stack. They
# still receive the multicast and broadcast queries; only the unicast sweep skips them
# unless one of them carries the default route.
_VIRTUAL_BRIDGES = ("br-", "docker", "veth", "virbr", "vmnet")

_SIOCGIFADDR = 0x8915
_SIOCGIFNETMASK = 0x891B
_SIOCGIFFLAGS = 0x8913
_IFF_UP = 0x1
_IFF_LOOPBACK = 0x8

# Resolved once so tests can exercise the Windows branch on any runner.
IS_WINDOWS = os.name == "nt"

# One PowerShell invocation returns addresses, adapter state and the IPv4 default
# route. Fixed argv, no user input, JSON out; Windows PowerShell 5.1 ships with the
# NetTCPIP module on Windows 10 and 11. ``-ErrorAction SilentlyContinue`` keeps a
# missing route or a half-installed adapter from turning into an exception.
_WINDOWS_REPORT_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue';"
    "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
    "$addresses=@();$adapters=@();$routes=@();"
    "try{$addresses=@(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
    "Select-Object IPAddress,PrefixLength,InterfaceAlias,InterfaceIndex)}catch{};"
    "try{$adapters=@(Get-NetAdapter -ErrorAction SilentlyContinue | "
    "Select-Object ifIndex,Status)}catch{};"
    "try{$routes=@(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' "
    "-ErrorAction SilentlyContinue | "
    "Select-Object InterfaceIndex,InterfaceAlias,InterfaceMetric,RouteMetric)}catch{};"
    "[pscustomobject]@{addresses=$addresses;adapters=$adapters;routes=$routes} | "
    "ConvertTo-Json -Depth 4 -Compress"
)
# PowerShell starts in about a second on an idle host; a loaded runner can take far
# longer to autoload NetTCPIP, and a timeout here costs the caller real netmasks.
_WINDOWS_REPORT_TIMEOUT = 20.0


@dataclass(frozen=True)
class Interface:
    """One up IPv4 interface and the addresses it can reach directly."""

    name: str
    address: str
    netmask: str
    broadcast: str | None = None
    is_loopback: bool = False

    @property
    def network(self) -> ipaddress.IPv4Network:
        network = ipaddress.ip_network(f"{self.address}/{self.netmask}", strict=False)
        if not isinstance(network, ipaddress.IPv4Network):  # pragma: no cover - IPv4 input
            raise ValueError(f"not an IPv4 network: {self.address}/{self.netmask}")
        return network

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "address": self.address,
            "netmask": self.netmask,
            "network": str(self.network),
            "broadcast": self.broadcast,
        }


@dataclass(frozen=True)
class Discovery:
    """The Cores found, how each was reached, and the network that was searched."""

    cores: list[CoreAnnouncement]
    sources: dict[str, list[str]]
    interfaces: list[Interface]
    tailscale_peers: list[str]
    duration_ms: int
    hosts_scanned: int

    def to_dict(self) -> dict[str, object]:
        return {
            "cores": [core.to_dict() | {"source": self.sources.get(_key(core), [])} for core in self.cores],
            "interfaces": [interface.to_dict() for interface in self.interfaces],
            "tailscale_peers": list(self.tailscale_peers),
            "duration_ms": self.duration_ms,
            "hosts_scanned": self.hosts_scanned,
        }


@dataclass
class _Probe:
    sources: dict[str, list[str]] = field(default_factory=dict)
    announcements: dict[str, CoreAnnouncement] = field(default_factory=dict)

    def add(self, announcement: CoreAnnouncement, source: str) -> None:
        key = _key(announcement)
        self.announcements.setdefault(key, announcement)
        sources = self.sources.setdefault(key, [])
        if source not in sources:
            sources.append(source)


def _key(announcement: CoreAnnouncement) -> str:
    return announcement.unique_id or f"{announcement.host}:{announcement.port}"


def _ioctl(sock: socket.socket, request: int, name: str) -> bytes:
    # Imported here so Windows, which has no fcntl module, still loads discovery.
    fcntl = importlib.import_module("fcntl")
    ioctl = getattr(fcntl, "ioctl")  # noqa: B009 - typeshed omits fcntl.ioctl on win32
    return bytes(ioctl(sock.fileno(), request, struct.pack("256s", name.encode("utf-8")[:15])))


def _linux_interfaces() -> list[Interface]:
    if IS_WINDOWS:
        return []  # pragma: no cover - Windows uses the PowerShell report
    found: list[Interface] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for _index, name in socket.if_nameindex():
            try:
                flags = struct.unpack("H", _ioctl(sock, _SIOCGIFFLAGS, name)[16:18])[0]
                if not flags & _IFF_UP:
                    continue
                address = socket.inet_ntoa(_ioctl(sock, _SIOCGIFADDR, name)[20:24])
                netmask = socket.inet_ntoa(_ioctl(sock, _SIOCGIFNETMASK, name)[20:24])
            except OSError:
                continue
            try:
                network = ipaddress.ip_network(f"{address}/{netmask}", strict=False)
            except ValueError:
                continue
            found.append(
                Interface(
                    name=name,
                    address=address,
                    netmask=netmask,
                    broadcast=str(network.broadcast_address) if network.prefixlen < 31 else None,
                    is_loopback=bool(flags & _IFF_LOOPBACK) or address.startswith("127."),
                )
            )
    return found


def _ifconfig_interfaces() -> list[Interface]:
    """macOS and the BSDs: parse ``ifconfig -a``; no network traffic, no extra dependency."""
    binary = shutil.which("ifconfig")
    if binary is None:
        return []
    try:
        output = subprocess.run(  # noqa: S603 - fixed argv, resolved binary
            [binary, "-a"], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found: list[Interface] = []
    current: str | None = None
    flags = ""
    for line in output.splitlines():
        if line and not line[0].isspace():
            current, _, rest = line.partition(":")
            flags = rest
        elif current is not None and "inet " in line:
            parts = line.split()
            if "inet" not in parts:
                continue
            address = parts[parts.index("inet") + 1]
            netmask = "255.255.255.0"
            broadcast = None
            if "netmask" in parts:
                raw = parts[parts.index("netmask") + 1]
                netmask = socket.inet_ntoa(struct.pack("!I", int(raw, 16))) if raw.startswith("0x") else raw
            if "broadcast" in parts:
                broadcast = parts[parts.index("broadcast") + 1]
            try:
                network = ipaddress.ip_network(f"{address}/{netmask}", strict=False)
            except ValueError:
                continue
            found.append(
                Interface(
                    name=current,
                    address=address,
                    netmask=netmask,
                    broadcast=broadcast or (str(network.broadcast_address) if network.prefixlen < 31 else None),
                    is_loopback=address.startswith("127.") or "LOOPBACK" in flags.upper(),
                )
            )
    return found


def _hostname_interfaces() -> list[Interface]:
    """Last resort (odd containers): the host's own addresses, assumed /24."""
    try:
        _name, _aliases, addresses = socket.gethostbyname_ex(socket.gethostname())
    except OSError:
        return []
    return [
        Interface(name=f"host-{index}", address=address, netmask="255.255.255.0")
        for index, address in enumerate(addresses)
        if not address.startswith("127.")
    ]


def _report_rows(value: object) -> list[dict[str, object]]:
    """PowerShell's ConvertTo-Json collapses a one-element array to an object."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _int_field(row: dict[str, object], key: str) -> int | None:
    value = row.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _windows_report_state(payload: object) -> tuple[list[Interface], str | None]:
    """Build interfaces and the default-route name from one recorded PowerShell report.

    Pure: the parser is unit-tested from a fixture recorded on Windows 11, so the
    semantics of the report are proven on every runner even though the command only
    runs on Windows.
    """
    if not isinstance(payload, dict):
        return [], None
    adapters = _report_rows(payload.get("adapters"))
    up_indexes: set[int] | None = None
    if adapters:
        up_indexes = {
            index
            for row in adapters
            if (index := _int_field(row, "ifIndex")) is not None
            and str(row.get("Status") or "").strip().casefold() == "up"
        }

    found: list[Interface] = []
    seen: set[tuple[str, str]] = set()
    for row in _report_rows(payload.get("addresses")):
        address = row.get("IPAddress")
        prefix = _int_field(row, "PrefixLength")
        index = _int_field(row, "InterfaceIndex")
        if not isinstance(address, str) or prefix is None or not 0 <= prefix <= 32:
            continue
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if not isinstance(parsed, ipaddress.IPv4Address):
            continue
        loopback = address.startswith("127.")
        if not loopback and up_indexes is not None and index not in up_indexes:
            continue
        alias = row.get("InterfaceAlias")
        name = str(alias).strip() if isinstance(alias, str) and alias.strip() else f"if{index or 0}"
        if (name, address) in seen:
            continue
        seen.add((name, address))
        network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
        found.append(
            Interface(
                name=name,
                address=address,
                netmask=str(network.netmask),
                broadcast=str(network.broadcast_address) if network.prefixlen < 31 else None,
                is_loopback=loopback,
            )
        )

    default: str | None = None
    routes = _report_rows(payload.get("routes"))
    if routes:

        def route_rank(row: dict[str, object]) -> tuple[int, int, int]:
            interface_metric = _int_field(row, "InterfaceMetric")
            route_metric = _int_field(row, "RouteMetric")
            return (
                (interface_metric or 0) + (route_metric or 0),
                route_metric or 0,
                _int_field(row, "InterfaceIndex") or 0,
            )

        best = min(routes, key=route_rank)
        alias = best.get("InterfaceAlias")
        candidate = str(alias).strip() if isinstance(alias, str) else ""
        names = {interface.name for interface in found}
        default = candidate if candidate in names else None
    return found, default


@functools.lru_cache(maxsize=1)
def _windows_report() -> tuple[list[Interface], str | None] | None:
    """Addresses, netmasks and the default route from one bounded PowerShell call.

    Cached for the process: ``ipv4_interfaces`` and ``default_interface_name`` are
    both called during one discovery, and PowerShell costs about a second to start.
    """
    binary = shutil.which("powershell") or shutil.which("pwsh")
    if binary is None:
        return None
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, resolved binary, no shell
            [binary, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_REPORT_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_WINDOWS_REPORT_TIMEOUT,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return _windows_report_state(payload)


def ipv4_interfaces() -> list[Interface]:
    """Every up IPv4 interface, with loopback kept so callers can report it."""
    if IS_WINDOWS:
        state = _windows_report()
        found = state[0] if state is not None else []
        found = found or _hostname_interfaces()
    else:
        found = _linux_interfaces() or _ifconfig_interfaces() or _hostname_interfaces()
    return sorted(found, key=lambda interface: (interface.is_loopback, interface.name))


def _proc_default_interface() -> str | None:
    try:
        with open("/proc/net/route", encoding="utf-8") as handle:
            next(handle)
            for line in handle:
                fields = line.split()
                if len(fields) >= 4 and fields[1] == "00000000" and int(fields[3], 16) & 0x2:
                    return fields[0]
    except (OSError, StopIteration, ValueError):
        pass
    return None


def _route_get_default_interface() -> str | None:
    binary = shutil.which("route")
    if binary:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            output = subprocess.run(  # noqa: S603 - fixed argv, resolved binary
                [binary, "-n", "get", "default"], capture_output=True, text=True, timeout=3, check=False
            ).stdout
            for line in output.splitlines():
                key, separator, value = line.partition(":")
                if separator and key.strip() == "interface":
                    return value.strip()
    return None


def default_interface_name() -> str | None:
    """The interface carrying the default IPv4 route, when the OS exposes it."""
    if IS_WINDOWS:
        state = _windows_report()
        return state[1] if state is not None else None
    return _proc_default_interface() or _route_get_default_interface()


def tailscale_peer_ips(timeout: float = TAILSCALE_TIMEOUT) -> list[str]:
    """IPv4 addresses of Tailscale peers, read from ``tailscale status --json``."""
    binary = shutil.which("tailscale")
    if binary is None:
        return []
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, resolved binary
            [binary, "status", "--json"], capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0 or not result.stdout.strip():
        return []
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    peers = payload.get("Peer") if isinstance(payload, dict) else None
    if not isinstance(peers, dict):
        return []
    online: list[str] = []
    offline: list[str] = []
    for peer in peers.values():
        if not isinstance(peer, dict):
            continue
        addresses = peer.get("TailscaleIPs")
        if not isinstance(addresses, list):
            continue
        bucket = online if peer.get("Online") else offline
        for address in addresses:
            if isinstance(address, str) and ":" not in address and address not in bucket:
                bucket.append(address)
    return online + offline


def subnet_hosts(interface: Interface, *, max_hosts: int = MAX_PROBE_HOSTS) -> list[str]:
    """Candidate hosts on an interface: its own /24, or its subnet when that is narrower."""
    if interface.is_loopback or interface.network.prefixlen <= 0:
        return []
    if interface.network.prefixlen < 24:
        network = ipaddress.ip_network(f"{interface.address}/24", strict=False)
    else:
        network = interface.network
    if network.num_addresses <= 2:
        return []
    addresses = [str(address) for address in network.hosts() if str(address) != interface.address]
    return addresses[:max_hosts]


def candidate_hosts(
    interfaces: Sequence[Interface],
    *,
    max_hosts: int = MAX_PROBE_HOSTS,
    extra: Sequence[str] = (),
) -> list[tuple[str, Interface | None]]:
    """Hosts to unicast-probe, default-route interface first, then the others, capped."""
    default = default_interface_name()

    def rank(interface: Interface) -> tuple[bool, bool, str]:
        virtual = interface.name.startswith(_VIRTUAL_BRIDGES)
        return (interface.name != default, virtual, interface.name)

    ordered = sorted((interface for interface in interfaces if not interface.is_loopback), key=rank)
    picked: list[tuple[str, Interface | None]] = []
    seen: set[str] = set()
    for address in extra:
        if address not in seen:
            picked.append((address, None))
            seen.add(address)
    for interface in ordered:
        for address in subnet_hosts(interface, max_hosts=max_hosts):
            if address in seen:
                continue
            picked.append((address, interface))
            seen.add(address)
            if len(picked) >= max_hosts:
                return picked
    return picked


def _port_open(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def tcp_scan(hosts: Sequence[str], port: int = ROON_WS_PORT, *, timeout: float = TCP_TIMEOUT) -> list[str]:
    """Hosts whose TCP ``port`` accepts a connection, bounded by a worker pool."""
    if not hosts:
        return []
    with ThreadPoolExecutor(max_workers=min(TCP_WORKERS, len(hosts))) as pool:
        results = list(pool.map(lambda host: _port_open(host, port, timeout), hosts))
    return [host for host, open_ in zip(hosts, results, strict=True) if open_]


def identify(host: str, port: int = ROON_WS_PORT, *, timeout: float = 1.5) -> CoreAnnouncement | None:
    """Ask a host for ``registry:1/info``: read-only proof that it is a Roon Core."""
    try:
        info = probe_core(host, port, timeout=timeout)
    except Exception:  # noqa: BLE001 - any refusal means "not a Core we can use"
        return None
    core_id = str(info.get("core_id") or "")
    if not core_id:
        return None
    return CoreAnnouncement(
        host=host,
        port=port,
        display_name=str(info.get("display_name") or core_id),
        display_version=str(info.get("display_version") or "") or None,
        unique_id=core_id,
        core_id=core_id,
    )


def probe(
    timeout: float = UDP_WAIT,
    *,
    interfaces: Sequence[Interface] | None = None,
    tailscale: bool = True,
    tcp: bool = True,
    max_hosts: int = MAX_PROBE_HOSTS,
    sood_port: int = SOOD_PORT,
    tcp_port: int = ROON_WS_PORT,
    extra_hosts: Sequence[str] = (),
) -> Discovery:
    """Find Cores on every reachable network. Read-only and bounded to a few seconds."""
    started = time.monotonic()
    found_interfaces = list(interfaces) if interfaces is not None else ipv4_interfaces()
    candidates = candidate_hosts(found_interfaces, max_hosts=max_hosts, extra=extra_hosts)
    peers = tailscale_peer_ips() if tailscale else []

    udp_targets: list[tuple[str, int]] = [("255.255.255.255", sood_port)]
    udp_targets.extend(
        (interface.broadcast, sood_port)
        for interface in found_interfaces
        if interface.broadcast and not interface.is_loopback
    )
    seen_targets = set(udp_targets)
    for address in [*peers, *(host for host, _interface in candidates)]:
        target = (address, sood_port)
        if target not in seen_targets:
            udp_targets.append(target)
            seen_targets.add(target)

    announcements = sood_discover(
        timeout,
        targets=udp_targets,
        interfaces=[interface.address for interface in found_interfaces if not interface.is_loopback],
    )
    result = _Probe()
    direct = {address for address, _interface in candidates}
    peer_set = set(peers)
    for announcement in announcements:
        if announcement.host in peer_set:
            result.add(announcement, "tailscale")
        elif announcement.host in direct:
            result.add(announcement, "unicast")
        else:
            result.add(announcement, "multicast/broadcast")

    if tcp:
        unanswered = [
            address
            for address in [*(host for host, _interface in candidates), *peers]
            if address not in {announcement.host for announcement in announcements}
        ]
        for host in tcp_scan(list(dict.fromkeys(unanswered)), tcp_port):
            found_core = identify(host, tcp_port)
            if found_core is not None:
                result.add(found_core, "tailscale" if host in peer_set else "tcp")

    cores = sorted(result.announcements.values(), key=lambda core: (core.display_name.casefold(), core.host))
    return Discovery(
        cores=cores,
        sources=result.sources,
        interfaces=found_interfaces,
        tailscale_peers=peers,
        duration_ms=int((time.monotonic() - started) * 1000),
        hosts_scanned=len(candidates) + len(peers),
    )


def slugify(name: str) -> str:
    """A config core name from a Core's display name."""
    slug = "".join(character if character.isalnum() else "-" for character in name.casefold()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "core"


def core_config_for(announcement: CoreAnnouncement) -> CoreConfig:
    return CoreConfig(
        name=slugify(announcement.display_name),
        host=announcement.host,
        port=announcement.port,
        unique_id=announcement.unique_id,
    )


def auto_configure(
    settings: Settings, *, timeout: float = UDP_WAIT, save_it: bool = True
) -> tuple[CoreConfig, Settings, Discovery]:
    """First-run path: discover, then use the only Core found or report the choice.

    Writes the chosen Core to the config so later commands do not scan again, unless
    ``save_it`` is false: a dry run resolves the Core it would use without touching
    ``config.toml``. Raises ``core_not_found`` when nothing answers and
    ``several_cores`` when more than one does; neither writes anything.
    """
    report = probe(timeout)
    if not report.cores:
        raise NotFoundError(
            "core_not_found",
            "no Roon Core answered discovery",
            hint="check that the Core is on a network this machine can reach, then run `roonctl discover` "
            "or pass --host HOST; a Core behind a router or on another network with no route cannot be found",
        )
    if len(report.cores) > 1:
        candidates = [core.to_dict() for core in report.cores]
        raise AmbiguousError(
            "several_cores",
            f"{len(candidates)} Roon Cores answered discovery",
            query="discovery",
            candidates=candidates,
            hint="choose one with `roonctl config core add NAME --host HOST`, then pass `--core NAME`; "
            "or pass --host HOST for a single command",
        )
    core = core_config_for(report.cores[0])
    updated = replace(replace_core(settings, core), default_core=core.name)
    if save_it:
        save(updated)
    return core, updated, report


def _answers_as(host: str, port: int, expected_id: str, *, timeout: float = 1.5) -> bool:
    """Read-only TCP proof that ``host`` reports the Core id we expect.

    A discovery reply alone must never rewrite a configured address: the host has to
    pass the same ``registry:1/info`` check a connection uses, or an unauthenticated
    broadcast can move the stored pairing token to another machine.
    """
    try:
        info = probe_core(host, port, timeout=timeout)
    except Exception:  # noqa: BLE001 - any refusal means "not the Core we expected"
        return False
    return str(info.get("core_id") or "") == expected_id


def rebind_core(settings: Settings, name: str, announcement: CoreAnnouncement) -> Settings:
    """Update a named Core's address after its unique id was found somewhere else."""
    current = settings.cores[name]
    if not current.unique_id or not _answers_as(announcement.host, announcement.port, current.unique_id):
        raise ConnectError(
            f"{announcement.host}:{announcement.port} did not prove it is the Core named {name}",
            hint="run `roonctl discover` again, or check that the Core is on a reachable network",
            code="core_mismatch",
            details={"core": name, "host": announcement.host, "port": announcement.port},
        )
    updated = replace_core(
        settings,
        CoreConfig(name=name, host=announcement.host, port=announcement.port, unique_id=current.unique_id),
    )
    save(updated)
    return updated


def reconcile(
    settings: Settings, cores: Iterable[CoreAnnouncement], *, write: bool = True
) -> tuple[Settings, list[dict[str, object]]]:
    """Follow configured Cores whose unique id now answers from another address."""
    by_id = {core.unique_id: core for core in cores if core.unique_id}
    changes: list[dict[str, object]] = []
    updated = settings
    for name, configured in settings.cores.items():
        if not configured.unique_id:
            continue
        found = by_id.get(configured.unique_id)
        if found is None or (found.host == configured.host and found.port == configured.port):
            continue
        if not _answers_as(found.host, found.port, configured.unique_id):
            continue
        changes.append(
            {"name": name, "unique_id": configured.unique_id, "old_host": configured.host, "new_host": found.host}
        )
        updated = replace_core(
            updated,
            CoreConfig(name=name, host=found.host, port=found.port, unique_id=configured.unique_id),
        )
    if changes and write:
        save(updated)
    return updated, changes
