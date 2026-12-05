"""Discovery: interface enumeration, bounded sweeps, and the first-run config path."""

from __future__ import annotations

import io
import json
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from roonctl import discovery, sood
from roonctl.config import CoreConfig, Settings, load, save
from roonctl.discovery import (
    Discovery,
    Interface,
    auto_configure,
    candidate_hosts,
    probe,
    reconcile,
    subnet_hosts,
    tailscale_peer_ips,
)
from roonctl.errors import AmbiguousError, ConnectError, NotFoundError
from roonctl.sood import SOOD_MULTICAST_IP, SOOD_PORT, SOOD_VERSION, CoreAnnouncement
from roonctl.tokens import TokenStore

from .fake_core import TOKEN, FakeRoonCore
from .helpers import json_out, run_cli
from .test_sood_discover import _reply

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _windows_report_fixture() -> object:
    return json.loads((FIXTURES / "windows-netip-report.json").read_text(encoding="utf-8"))


def _report(*cores: CoreAnnouncement, interfaces: list[Interface] | None = None) -> Discovery:
    return Discovery(
        cores=list(cores),
        sources={core.unique_id or f"{core.host}:{core.port}": ["unicast"] for core in cores},
        interfaces=interfaces or [Interface("test0", "192.0.2.5", "255.255.255.0", "192.0.2.255")],
        tailscale_peers=[],
        duration_ms=1,
        hosts_scanned=1,
    )


def _announcement(host: str, port: int, unique_id: str, name: str = "Test Core") -> CoreAnnouncement:
    return CoreAnnouncement(host=host, port=port, display_name=name, display_version="2.75", unique_id=unique_id)


def _settings(tmp_path: Path, *cores: CoreConfig) -> Settings:
    settings = Settings(
        path=tmp_path / "config.toml",
        cores={core.name: core for core in cores},
        default_core=cores[0].name if cores else None,
    )
    if cores:
        save(settings)
    return settings


def test_subnet_hosts_slices_a_wide_network_to_the_local_24() -> None:
    interface = Interface("eth0", "172.19.50.44", "255.255.240.0", "172.19.63.255")
    hosts = subnet_hosts(interface)
    assert len(hosts) == 253
    assert "172.19.50.44" not in hosts
    assert "172.19.50.1" in hosts
    assert "172.19.50.254" in hosts
    assert "172.19.51.1" not in hosts


def test_subnet_hosts_respects_a_network_narrower_than_24() -> None:
    interface = Interface("eth0", "192.0.2.10", "255.255.255.128")
    hosts = subnet_hosts(interface)
    assert hosts == [f"192.0.2.{last}" for last in range(1, 10)] + [f"192.0.2.{last}" for last in range(11, 127)]


def test_subnet_hosts_skips_loopback_and_point_to_point() -> None:
    assert subnet_hosts(Interface("lo", "127.0.0.1", "255.0.0.0", None, is_loopback=True)) == []
    assert subnet_hosts(Interface("tailscale0", "100.64.0.1", "255.255.255.255", None)) == []


def test_candidate_hosts_puts_the_default_route_interface_first_and_caps_the_sweep(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "default_interface_name", lambda: "wan0")
    interfaces = [
        Interface("docker0", "172.17.0.1", "255.255.0.0", "172.17.0.255"),
        Interface("wan0", "192.0.2.5", "255.255.255.0", "192.0.2.255"),
    ]
    hosts = candidate_hosts(interfaces, max_hosts=10, extra=["203.0.113.9"])
    assert hosts[0] == ("203.0.113.9", None)
    assert [host for host, _interface in hosts[1:]] == [
        "192.0.2.1",
        "192.0.2.2",
        "192.0.2.3",
        "192.0.2.4",
        "192.0.2.6",
        "192.0.2.7",
        "192.0.2.8",
        "192.0.2.9",
        "192.0.2.10",
    ]


def test_tailscale_peer_ips_reads_online_peers_before_offline_ones(monkeypatch) -> None:
    payload = {
        "Peer": {
            "a": {"Online": False, "TailscaleIPs": ["100.64.0.9", "fd7a::1"]},
            "b": {"Online": True, "TailscaleIPs": ["100.64.0.7", "100.64.0.8"]},
            "c": {"Online": True, "TailscaleIPs": []},
        }
    }
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: "/usr/bin/tailscale")
    monkeypatch.setattr(
        discovery.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, stdout=json.dumps(payload), stderr=""),
    )
    assert tailscale_peer_ips() == ["100.64.0.7", "100.64.0.8", "100.64.0.9"]


def test_tailscale_peer_ips_is_empty_without_the_binary(monkeypatch) -> None:
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: None)
    assert tailscale_peer_ips() == []


def test_probe_finds_a_core_over_unicast_sood_with_no_multicast(monkeypatch) -> None:
    sends: list[str] = []
    real_sendto = socket.socket.sendto

    def spy(self: socket.socket, data: Any, *args: Any) -> int:
        sends.append(f"try {args[-1]}")
        try:
            return real_sendto(self, data, *args)
        except OSError as exc:
            sends.append(f"raise {args[-1]} {exc!r}")
            raise

    monkeypatch.setattr(socket.socket, "sendto", spy)
    # candidate_hosts() asks for the default route first; on Windows that is a PowerShell
    # call that can outlast this test's receive window on a loaded runner, so stub it.
    monkeypatch.setattr(discovery, "default_interface_name", lambda: None)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("127.0.0.1", 0))
        server.settimeout(10)
        port = server.getsockname()[1]
        received: list[tuple[int, tuple[str, int]]] = []

        def responder() -> None:
            _query, address = server.recvfrom(4096)
            received.append((len(_query), address))
            server.sendto(
                _reply(
                    {
                        "display_name": "Unicast Core",
                        "display_version": "2.75",
                        "unique_id": "core-unicast",
                        "http_port": "9100",
                        "service_id": "00720724-5143-4a9b-abac-0e50cba674bb",
                    }
                ),
                address,
            )

        thread = threading.Thread(target=responder, daemon=True)
        thread.start()
        found = probe(
            timeout=2.0,
            interfaces=[],
            tailscale=False,
            tcp=False,
            extra_hosts=["127.0.0.1"],
            sood_port=port,
        )
        thread.join(timeout=2)
    assert [core.display_name for core in found.cores] == ["Unicast Core"], (
        f"server saw {received}; sends {sends}; scanned {found.hosts_scanned}; sources {found.sources}"
    )
    assert found.sources["core-unicast"] == ["unicast"]


def test_probe_falls_back_to_tcp_9330_and_registry_info(core: FakeRoonCore) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as closed:
        closed.bind(("127.0.0.1", 0))
        dead_port = closed.getsockname()[1]
    found = probe(
        timeout=0.2,
        interfaces=[],
        tailscale=False,
        tcp=True,
        extra_hosts=["127.0.0.1"],
        sood_port=dead_port,
        tcp_port=core.port,
    )
    assert [item.unique_id for item in found.cores] == ["core-test-0001"]
    assert found.sources["core-test-0001"] == ["tcp"]


def test_sood_sends_multicast_once_per_interface_and_then_the_targets(monkeypatch) -> None:
    sends: list[tuple[bytes, tuple[str, int]]] = []
    options: list[tuple[int, int, bytes]] = []

    class Recorder:
        def __enter__(self) -> Recorder:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def setsockopt(self, level: int, option: int, value: bytes) -> None:
            options.append((level, option, value))

        def bind(self, _address: tuple[str, int]) -> None:
            return None

        def sendto(self, packet: bytes, address: tuple[str, int]) -> None:
            sends.append((packet, address))

        def settimeout(self, _timeout: float) -> None:
            return None

        def recvfrom(self, _size: int) -> tuple[bytes, tuple[str, int]]:
            raise TimeoutError

    monkeypatch.setattr(sood.socket, "socket", lambda *_args: Recorder())
    sood.discover(timeout=0.01, targets=[("192.0.2.255", SOOD_PORT)], interfaces=["192.0.2.5", "198.51.100.7"])
    assert [address for _packet, address in sends] == [
        (SOOD_MULTICAST_IP, SOOD_PORT),
        (SOOD_MULTICAST_IP, SOOD_PORT),
        ("192.0.2.255", SOOD_PORT),
    ]
    multicast_faces = [value for level, option, value in options if option == socket.IP_MULTICAST_IF]
    assert multicast_faces == [socket.inet_aton("192.0.2.5"), socket.inet_aton("198.51.100.7")]
    assert sends[0][0][:5] == b"SOOD" + bytes([SOOD_VERSION])


def test_auto_configure_remembers_the_only_core(monkeypatch, tmp_path: Path) -> None:
    reported = _announcement("192.0.2.44", 9330, "core-one", "Test Core")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(reported))
    settings = _settings(tmp_path)
    core, updated, report = auto_configure(settings)
    assert core.name == "test-core" and core.unique_id == "core-one"
    assert updated.default_core == "test-core"
    assert report.cores == [reported]
    saved = load(settings.path)
    assert saved.cores["test-core"].unique_id == "core-one"
    assert saved.cores["test-core"].host == "192.0.2.44"


def test_auto_configure_reports_several_cores_and_writes_nothing(monkeypatch, tmp_path: Path) -> None:
    one = _announcement("192.0.2.44", 9330, "core-one", "One")
    two = _announcement("192.0.2.45", 9330, "core-two", "Two")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(one, two))
    settings = _settings(tmp_path)
    with pytest.raises(AmbiguousError) as excinfo:
        auto_configure(settings)
    assert excinfo.value.code == "several_cores"
    assert len(excinfo.value.to_dict()["details"]["candidates"]) == 2
    assert not settings.path.exists()


def test_auto_configure_reports_no_core(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report())
    with pytest.raises(NotFoundError) as excinfo:
        auto_configure(_settings(tmp_path))
    assert excinfo.value.code == "core_not_found"


def test_reconcile_follows_a_unique_id_to_its_new_address(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(discovery, "probe_core", lambda *_a, **_k: {"core_id": "core-one"})
    settings = _settings(tmp_path, CoreConfig(name="main", host="192.0.2.10", port=9330, unique_id="core-one"))
    moved = _announcement("192.0.2.99", 9330, "core-one")
    updated, changes = reconcile(settings, [moved])
    assert changes == [{"name": "main", "unique_id": "core-one", "old_host": "192.0.2.10", "new_host": "192.0.2.99"}]
    assert updated.cores["main"].host == "192.0.2.99"
    assert load(settings.path).cores["main"].host == "192.0.2.99"


def test_reconcile_can_preview_without_writing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(discovery, "probe_core", lambda *_a, **_k: {"core_id": "core-one"})
    settings = _settings(tmp_path, CoreConfig(name="main", host="192.0.2.10", port=9330, unique_id="core-one"))
    moved = _announcement("192.0.2.99", 9330, "core-one")
    _updated, changes = reconcile(settings, [moved], write=False)
    assert changes
    assert load(settings.path).cores["main"].host == "192.0.2.10"


def test_reconcile_keeps_the_address_when_the_probe_reports_another_core(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(discovery, "probe_core", lambda *_a, **_k: {"core_id": "someone-else"})
    settings = _settings(tmp_path, CoreConfig(name="main", host="192.0.2.10", port=9330, unique_id="core-one"))
    moved = _announcement("192.0.2.99", 9330, "core-one")
    updated, changes = reconcile(settings, [moved])
    assert changes == []
    assert updated.cores["main"].host == "192.0.2.10"
    assert load(settings.path).cores["main"].host == "192.0.2.10"


def test_reconcile_keeps_the_address_when_the_probe_refuses(tmp_path: Path, monkeypatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise OSError("connection refused")

    monkeypatch.setattr(discovery, "probe_core", refuse)
    settings = _settings(tmp_path, CoreConfig(name="main", host="192.0.2.10", port=9330, unique_id="core-one"))
    moved = _announcement("192.0.2.99", 9330, "core-one")
    updated, changes = reconcile(settings, [moved])
    assert changes == []
    assert updated.cores["main"].host == "192.0.2.10"


def test_rebind_core_requires_tcp_proof_of_the_core_id(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(discovery, "probe_core", lambda *_a, **_k: {"core_id": "someone-else"})
    settings = _settings(tmp_path, CoreConfig(name="main", host="192.0.2.10", port=9330, unique_id="core-one"))
    moved = _announcement("192.0.2.99", 9330, "core-one")
    with pytest.raises(ConnectError) as excinfo:
        discovery.rebind_core(settings, "main", moved)
    assert excinfo.value.code == "core_mismatch"
    assert load(settings.path).cores["main"].host == "192.0.2.10"


def test_first_command_discovers_and_uses_the_only_core(monkeypatch, tmp_path: Path, core: FakeRoonCore) -> None:
    reported = _announcement(core.host, core.port, "core-test-0001", "Test Core")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(reported))
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set("core-test-0001", TOKEN)
    env = {"ROONCTL_CONFIG": str(tmp_path / "config.toml"), "ROONCTL_TOKENS": str(tokens.path)}
    code, data, err = json_out(["zones"], env)
    assert code == 0, err
    assert len(data) == 2
    saved = load(tmp_path / "config.toml")
    assert saved.default_core == "test-core"
    assert saved.cores["test-core"].unique_id == "core-test-0001"


def test_first_command_lists_several_cores_and_writes_nothing(monkeypatch, tmp_path: Path) -> None:
    one = _announcement("192.0.2.44", 9330, "core-one", "One")
    two = _announcement("192.0.2.45", 9330, "core-two", "Two")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(one, two))
    env = {"ROONCTL_CONFIG": str(tmp_path / "config.toml"), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, _data, err = run_cli(["zones"], env)
    assert code == 6
    payload = json.loads(err)
    assert payload["error"]["code"] == "several_cores"
    assert {candidate["host"] for candidate in payload["error"]["details"]["candidates"]} == {
        "192.0.2.44",
        "192.0.2.45",
    }
    assert not (tmp_path / "config.toml").exists()


def test_first_command_with_no_core_explains_the_options(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report())
    env = {"ROONCTL_CONFIG": str(tmp_path / "config.toml"), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, _data, err = run_cli(["zones"], env)
    assert code == 5
    payload = json.loads(err)
    assert payload["error"]["code"] == "core_not_found"
    assert "--host" in payload["error"]["hint"]


def test_first_command_that_is_not_paired_asks_for_pairing_without_waiting(
    monkeypatch, tmp_path: Path, core: FakeRoonCore
) -> None:
    reported = _announcement(core.host, core.port, "core-test-0001", "Test Core")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(reported))
    env = {"ROONCTL_CONFIG": str(tmp_path / "config.toml"), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, _data, err = run_cli(["zones"], env)
    assert code == 4
    payload = json.loads(err)
    assert payload["error"]["code"] == "auth_required"
    assert payload["error"]["details"]["core"]["unique_id"] == "core-test-0001"
    assert "roonctl pair" in payload["error"]["hint"]


def test_pair_with_no_config_discovers_and_shows_the_tap_message(
    monkeypatch, tmp_path: Path, core: FakeRoonCore
) -> None:
    reported = _announcement(core.host, core.port, "core-test-0001", "Test Core")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(reported))
    env = {"ROONCTL_CONFIG": str(tmp_path / "config.toml"), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, data, err = json_out(["pair", "--wait", "5"], env)
    assert code == 0, err
    assert data["paired"] is True
    assert TokenStore(tmp_path / "tokens.json").get("core-test-0001") == TOKEN
    assert load(tmp_path / "config.toml").cores["test-core"].unique_id == "core-test-0001"
    events = [json.loads(line) for line in err.splitlines() if line.strip()]
    assert any(event.get("event") == "waiting" and "Enable" in event.get("message", "") for event in events)


def test_discover_dry_run_previews_a_moved_core_without_writing(monkeypatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path, CoreConfig(name="main", host="192.0.2.10", port=9330, unique_id="core-one"))
    moved = _announcement("192.0.2.99", 9330, "core-one")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(moved))
    monkeypatch.setattr(discovery, "probe_core", lambda *_args, **_kwargs: {"core_id": "core-one"})
    env = {"ROONCTL_CONFIG": str(settings.path), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    code, data, err = json_out(["discover", "--dry-run"], env)
    assert code == 0, err
    assert data["dry_run"] is True
    assert data["updated"][0]["new_host"] == "192.0.2.99"
    assert load(settings.path).cores["main"].host == "192.0.2.10"


def test_configured_core_address_change_is_followed(monkeypatch, tmp_path: Path, core: FakeRoonCore) -> None:
    settings = _settings(tmp_path, CoreConfig(name="test", host="127.0.0.1", port=1, unique_id="core-test-0001"))
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set("core-test-0001", TOKEN)
    moved = _announcement(core.host, core.port, "core-test-0001", "Test Core")
    monkeypatch.setattr(discovery, "probe", lambda *_args, **_kwargs: _report(moved))
    env = {"ROONCTL_CONFIG": str(settings.path), "ROONCTL_TOKENS": str(tokens.path)}
    code, data, err = json_out(["zones"], env)
    assert code == 0, err
    assert len(data) == 2
    saved = load(settings.path)
    assert saved.cores["test"].host == core.host
    assert saved.cores["test"].port == core.port


class _FakeSocket:
    def __enter__(self) -> _FakeSocket:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def fileno(self) -> int:
        return 1


@pytest.mark.skipif(sys.platform == "win32", reason="Linux ioctl interface table")
def test_linux_interfaces_reads_ioctls_and_skips_unusable_rows(monkeypatch) -> None:
    flags_by_name = {
        "eth0": discovery._IFF_UP,
        "down0": 0,
        "loop0": discovery._IFF_UP | discovery._IFF_LOOPBACK,
        "badmask": discovery._IFF_UP,
    }
    address_by_name = {
        "eth0": "192.0.2.5",
        "down0": "192.0.2.6",
        "loop0": "127.0.0.1",
        "broken0": "192.0.2.7",
        "badmask": "192.0.2.8",
    }

    def fake_ioctl(_sock: object, request: int, name: str) -> bytes:
        if name == "broken0":
            raise OSError("gone")
        if request == discovery._SIOCGIFFLAGS:
            return b"\0" * 16 + struct.pack("H", flags_by_name[name]) + b"\0" * 4
        if request == discovery._SIOCGIFADDR:
            return b"\0" * 20 + socket.inet_aton(address_by_name[name])
        if name == "eth0":
            return b"\0" * 20 + socket.inet_aton("255.255.255.0")
        if name == "loop0":
            return b"\0" * 20 + socket.inet_aton("255.0.0.0")
        return b"\0" * 20 + socket.inet_aton("garbage")

    monkeypatch.setattr(discovery, "_ioctl", fake_ioctl)
    monkeypatch.setattr(discovery.socket, "socket", lambda *_args: _FakeSocket())
    monkeypatch.setattr(
        discovery.socket,
        "if_nameindex",
        lambda: [(1, "eth0"), (2, "down0"), (3, "loop0"), (4, "broken0"), (5, "badmask")],
    )
    interfaces = {interface.name: interface for interface in discovery._linux_interfaces()}
    assert set(interfaces) == {"eth0", "loop0"}
    assert interfaces["eth0"].network.prefixlen == 24
    assert interfaces["eth0"].broadcast == "192.0.2.255"
    assert interfaces["loop0"].is_loopback is True


def test_linux_interfaces_is_empty_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "IS_WINDOWS", True)
    assert discovery._linux_interfaces() == []


def test_ifconfig_parses_hex_netmasks_and_broadcasts(monkeypatch) -> None:
    output = """lo0: flags=8049<UP,LOOPBACK,RUNNING>
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST>
\tinet 192.0.2.5 netmask 0xffffff00 broadcast 192.0.2.255
utun0: flags=8051<UP,POINTOPOINT>
\tinet 100.64.0.2 --> 100.64.0.1 netmask 0xffffffff
bad0: flags=8863<UP>
\tinet 192.0.2.9 netmask 255.255.255.999
"""
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: "/sbin/ifconfig")
    monkeypatch.setattr(
        discovery.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, stdout=output, stderr=""),
    )
    interfaces = {interface.name: interface for interface in discovery._ifconfig_interfaces()}
    assert set(interfaces) == {"lo0", "en0", "utun0"}
    assert interfaces["lo0"].is_loopback is True
    assert interfaces["en0"].netmask == "255.255.255.0"
    assert interfaces["en0"].broadcast == "192.0.2.255"
    assert interfaces["utun0"].broadcast is None


def test_ifconfig_is_empty_without_the_binary_or_on_failure(monkeypatch) -> None:
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: None)
    assert discovery._ifconfig_interfaces() == []
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: "/sbin/ifconfig")

    def fail(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise OSError("no such file")

    monkeypatch.setattr(discovery.subprocess, "run", fail)
    assert discovery._ifconfig_interfaces() == []


def test_hostname_interfaces_uses_the_host_addresses_and_skips_loopback(monkeypatch) -> None:
    monkeypatch.setattr(discovery.socket, "gethostbyname_ex", lambda _name: ("host", [], ["127.0.0.1", "192.0.2.7"]))
    interfaces = discovery._hostname_interfaces()
    assert [(interface.name, interface.address) for interface in interfaces] == [("host-1", "192.0.2.7")]
    assert interfaces[0].netmask == "255.255.255.0"

    def fail(_name: str) -> tuple[str, list[str], list[str]]:
        raise OSError("no resolver")

    monkeypatch.setattr(discovery.socket, "gethostbyname_ex", fail)
    assert discovery._hostname_interfaces() == []


def test_windows_report_reads_real_masks_broadcasts_and_skips_down_adapters() -> None:
    interfaces, default = discovery._windows_report_state(_windows_report_fixture())
    by_name = {interface.name: interface for interface in interfaces}
    assert set(by_name) == {
        "WiFi",
        "vEthernet (WSL (Hyper-V firewall))",
        "vEthernet (Default Switch)",
        "Tailscale",
        "Loopback Pseudo-Interface 1",
    }
    assert by_name["WiFi"].address == "192.0.2.24"
    assert by_name["WiFi"].netmask == "255.255.255.0"
    assert by_name["WiFi"].broadcast == "192.0.2.255"
    assert str(by_name["WiFi"].network) == "192.0.2.0/24"
    assert by_name["vEthernet (WSL (Hyper-V firewall))"].netmask == "255.255.240.0"
    assert by_name["vEthernet (WSL (Hyper-V firewall))"].broadcast == "172.19.63.255"
    assert by_name["Tailscale"].netmask == "255.255.255.255"
    assert by_name["Tailscale"].broadcast is None
    assert by_name["Loopback Pseudo-Interface 1"].is_loopback is True
    # 169.254.x (disconnected WiFi 5) and 198.51.100.5 (disconnected Ethernet) are gone.
    assert default == "WiFi"


def test_windows_report_prefers_the_lowest_total_route_metric() -> None:
    payload = _windows_report_fixture()
    assert isinstance(payload, dict)
    payload["routes"] = list(reversed(payload["routes"]))
    interfaces, default = discovery._windows_report_state(payload)
    assert interfaces
    # Tailscale has the lower interface metric (5) but a 5000 route metric: 5005 vs 25.
    assert default == "WiFi"


def test_windows_report_accepts_single_object_entries_and_rejects_junk() -> None:
    payload = {
        "addresses": {"IPAddress": "192.0.2.30", "PrefixLength": 24, "InterfaceAlias": "Ethernet", "InterfaceIndex": 4},
        "adapters": {"ifIndex": 4, "Status": "Up"},
        "routes": {"InterfaceIndex": 4, "InterfaceAlias": "Ethernet", "InterfaceMetric": 10, "RouteMetric": 0},
    }
    interfaces, default = discovery._windows_report_state(payload)
    assert [(i.name, i.netmask, i.broadcast) for i in interfaces] == [("Ethernet", "255.255.255.0", "192.0.2.255")]
    assert default == "Ethernet"

    assert discovery._windows_report_state("not a report") == ([], None)
    junk = {
        "addresses": [{"IPAddress": "not-an-ip", "PrefixLength": 24}, {"IPAddress": "192.0.2.1", "PrefixLength": 99}]
    }
    assert discovery._windows_report_state(junk) == ([], None)


def test_windows_route_to_an_interface_without_an_address_is_not_reported() -> None:
    payload = {
        "addresses": [
            {"IPAddress": "192.0.2.30", "PrefixLength": 24, "InterfaceAlias": "Ethernet", "InterfaceIndex": 4}
        ],
        "adapters": [{"ifIndex": 4, "Status": "Up"}],
        "routes": [{"InterfaceIndex": 99, "InterfaceAlias": "utun9", "InterfaceMetric": 1, "RouteMetric": 0}],
    }
    assert discovery._windows_report_state(payload) == (
        [Interface("Ethernet", "192.0.2.30", "255.255.255.0", "192.0.2.255")],
        None,
    )


def test_ipv4_interfaces_uses_the_windows_report_then_falls_back(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "IS_WINDOWS", True)
    report = discovery._windows_report_state(_windows_report_fixture())
    monkeypatch.setattr(discovery, "_windows_report", lambda: report)
    assert {interface.name for interface in discovery.ipv4_interfaces()} == {
        "WiFi",
        "vEthernet (WSL (Hyper-V firewall))",
        "vEthernet (Default Switch)",
        "Tailscale",
        "Loopback Pseudo-Interface 1",
    }

    monkeypatch.setattr(discovery, "_windows_report", lambda: None)
    monkeypatch.setattr(discovery, "_hostname_interfaces", lambda: [Interface("host-0", "192.0.2.9", "255.255.255.0")])
    assert [interface.name for interface in discovery.ipv4_interfaces()] == ["host-0"]


def test_default_interface_name_uses_the_windows_report(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "IS_WINDOWS", True)
    monkeypatch.setattr(discovery, "_windows_report", lambda: ([], "WiFi"))
    assert discovery.default_interface_name() == "WiFi"
    monkeypatch.setattr(discovery, "_windows_report", lambda: None)
    assert discovery.default_interface_name() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows network only")
def test_live_windows_enumeration_reads_real_masks_and_the_default_route() -> None:
    discovery._windows_report.cache_clear()
    state = discovery._windows_report()
    if state is None:
        binary = discovery.shutil.which("powershell") or discovery.shutil.which("pwsh")
        assert binary is not None, "neither powershell nor pwsh is on PATH"
        detail = subprocess.run(  # noqa: S603 - fixed argv from the module under test
            [binary, "-NoProfile", "-NonInteractive", "-Command", discovery._WINDOWS_REPORT_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        pytest.fail(
            "PowerShell Get-NetIPAddress produced no JSON report: "
            f"rc={detail.returncode} out={detail.stdout[:300]!r} err={detail.stderr[:500]!r}"
        )
    assert state is not None
    interfaces, default = state
    assert interfaces, "PowerShell reported no IPv4 addresses"
    assert any(interface.address == "127.0.0.1" for interface in interfaces)
    assert all(interface.netmask for interface in interfaces)
    assert any(not interface.is_loopback for interface in interfaces), "runner has no real IPv4 address"
    assert default is not None, "runner has no IPv4 default route"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS network only")
def test_live_macos_ifconfig_and_default_route_parsers_read_the_runner() -> None:
    interfaces = discovery._ifconfig_interfaces()
    assert interfaces, "ifconfig -a parsed no interfaces"
    assert any(interface.is_loopback and interface.address.startswith("127.") for interface in interfaces)
    assert any(not interface.is_loopback for interface in interfaces), "runner has no real IPv4 interface"
    assert all(interface.netmask for interface in interfaces)
    assert discovery.default_interface_name(), "route -n get default named no interface"


def test_default_interface_name_reads_the_route_table(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "IS_WINDOWS", False)
    table = "Iface\tDestination\tGateway\tFlags\neth0\t00000000\t0101A8C0\t0003\t0\t0\t0\n"
    monkeypatch.setattr("builtins.open", lambda *_args, **_kwargs: io.StringIO(table))
    assert discovery.default_interface_name() == "eth0"


def test_default_interface_name_falls_back_to_route(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "IS_WINDOWS", False)
    monkeypatch.setattr("builtins.open", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("no proc")))
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: "/sbin/route")
    monkeypatch.setattr(
        discovery.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 0, stdout="   route to: default\ninterface: en0\n", stderr=""
        ),
    )
    assert discovery.default_interface_name() == "en0"


def test_default_interface_name_is_none_when_nothing_answers(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "IS_WINDOWS", False)
    monkeypatch.setattr("builtins.open", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("no proc")))
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: None)
    assert discovery.default_interface_name() is None


def test_tailscale_rejects_bad_output(monkeypatch) -> None:
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: "/usr/bin/tailscale")

    def responds(returncode: int, stdout: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(discovery.subprocess, "run", lambda *_a, **_k: responds(1, "{}"))
    assert discovery.tailscale_peer_ips() == []
    monkeypatch.setattr(discovery.subprocess, "run", lambda *_a, **_k: responds(0, ""))
    assert discovery.tailscale_peer_ips() == []
    monkeypatch.setattr(discovery.subprocess, "run", lambda *_a, **_k: responds(0, "not json"))
    assert discovery.tailscale_peer_ips() == []
    monkeypatch.setattr(discovery.subprocess, "run", lambda *_a, **_k: responds(0, "[]"))
    assert discovery.tailscale_peer_ips() == []
    monkeypatch.setattr(discovery.subprocess, "run", lambda *_a, **_k: responds(0, json.dumps({"Peer": 3})))
    assert discovery.tailscale_peer_ips() == []
    monkeypatch.setattr(
        discovery.subprocess,
        "run",
        lambda *_a, **_k: responds(0, json.dumps({"Peer": {"a": 1, "b": {"TailscaleIPs": "x"}, "c": {}}})),
    )
    assert discovery.tailscale_peer_ips() == []

    def fail(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.SubprocessError("boom")

    monkeypatch.setattr(discovery.subprocess, "run", fail)
    assert discovery.tailscale_peer_ips() == []


def test_identify_rejects_what_is_not_a_core(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "probe_core", lambda *_a, **_k: {"core_id": "core-one", "display_name": "One"})
    found = discovery.identify("192.0.2.5")
    assert found is not None and found.display_version is None and found.unique_id == "core-one"
    monkeypatch.setattr(discovery, "probe_core", lambda *_a, **_k: {"display_name": "no id"})
    assert discovery.identify("192.0.2.5") is None

    def refuse(*_args: object, **_kwargs: object) -> dict[str, str]:
        raise OSError("connection refused")

    monkeypatch.setattr(discovery, "probe_core", refuse)
    assert discovery.identify("192.0.2.5") is None


def test_tcp_scan_with_no_hosts_is_empty() -> None:
    assert discovery.tcp_scan([]) == []


def test_probe_labels_tailscale_and_multicast_answers(monkeypatch) -> None:
    peer = CoreAnnouncement("100.64.0.7", 9330, "Peer Core", "2.75", "core-peer")
    heard = CoreAnnouncement("192.0.2.77", 9330, "Near Core", "2.75", "core-near")
    monkeypatch.setattr(discovery, "tailscale_peer_ips", lambda: ["100.64.0.7"])
    monkeypatch.setattr(discovery, "sood_discover", lambda *_a, **_k: [peer, heard])
    found = discovery.probe(0.01, interfaces=[], tcp=False, extra_hosts=["192.0.2.50"])
    assert found.sources["core-peer"] == ["tailscale"]
    assert found.sources["core-near"] == ["multicast/broadcast"]


def test_probe_identifies_tcp_hosts_that_did_not_answer_sood(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "tailscale_peer_ips", list)
    monkeypatch.setattr(discovery, "sood_discover", lambda *_a, **_k: [])
    monkeypatch.setattr(discovery, "tcp_scan", lambda hosts, _port: list(hosts))
    monkeypatch.setattr(
        discovery,
        "identify",
        lambda host, _port: CoreAnnouncement(host, 9330, "TCP Core", "2.75", "core-tcp"),
    )
    found = discovery.probe(0.01, interfaces=[], tcp=True, extra_hosts=["192.0.2.50"])
    assert found.sources["core-tcp"] == ["tcp"]
    assert found.hosts_scanned == 1
