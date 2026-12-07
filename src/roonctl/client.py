"""Pairing and the connected client.

The handshake is: WebSocket to ``ws://host:port/api``, ``registry:1/info`` for the
Core id, then ``registry:1/register`` with the extension description and a token if
we already hold one. The first time, the Core answers with ``CONTINUE Registered``
only once the user taps Enable in Settings > Extensions, and that message carries
the token. Roon never sends a ``COMPLETE`` for registration, so the client treats a
``Registered`` of either verb as the end of the request.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from . import __version__
from .errors import AuthError, ConnectError, RoonTimeout
from .models import CoreInfo, CoreStatus, ExtensionBody, Output, Zone, as_mapping, parse_core_info, require_str
from .moo import MooConnection, MooMessage
from .services import REGISTRY, BrowseService, ImageService, TransportService
from .tokens import TokenStore

EXTENSION_ID = "com.roonctl.cli"
DISPLAY_NAME = "roonctl"
PUBLISHER = "roonctl (community)"
# Roon's register request requires an email field, but a real address must never ship.
# The Core accepts an empty string (verified against Roon 2.75): no inbox, no fake address.
EMAIL = ""
WEBSITE = "https://github.com/vikesh-c/roonctl"
REQUIRED_SERVICES = ("com.roonlabs.transport:2", "com.roonlabs.browse:1", "com.roonlabs.image:1")
PROVIDED_SERVICES = ("com.roonlabs.ping:1",)
# Roon answers registry:1/register with CONTINUE Registered, never a COMPLETE, so
# these names end the registration request whichever verb carries them.
REGISTER_RESULTS = frozenset({"Registered", "Unauthorized", "InvalidToken", "InvalidRequest"})

# Roon allows one live registration per extension id, so two processes take turns
# closing each other's socket. The loser of that race re-registers instead of failing:
# a fresh registration replaces the other side, and the documented consequence is that
# a live ``watch`` is the stream that gets replaced.
REGISTER_ATTEMPTS = 4
REGISTER_RETRY_DELAY = 0.25

WaitingHandler = Callable[[MooMessage], None]


@dataclass(frozen=True)
class CoreSession:
    core_id: str
    display_name: str
    display_version: str
    host: str
    port: int
    url: str
    authorized: bool
    extension_id: str = EXTENSION_ID
    extension_name: str = DISPLAY_NAME

    def to_dict(self) -> CoreStatus:
        return {
            "core_id": self.core_id,
            "display_name": self.display_name,
            "display_version": self.display_version,
            "host": self.host,
            "port": self.port,
            "url": self.url,
            "authorized": self.authorized,
            "extension_id": self.extension_id,
            "extension_name": self.extension_name,
        }


def extension_body(token: str | None) -> ExtensionBody:
    body: ExtensionBody = {
        "extension_id": EXTENSION_ID,
        "display_name": DISPLAY_NAME,
        "display_version": __version__,
        "publisher": PUBLISHER,
        "email": EMAIL,
        "website": WEBSITE,
        "required_services": list(REQUIRED_SERVICES),
        "optional_services": [],
        "provided_services": list(PROVIDED_SERVICES),
    }
    if token:
        body["token"] = token
    return body


def core_url(host: str, port: int) -> str:
    return f"ws://{host}:{port}/api"


def read_info(conn: MooConnection, *, timeout: float) -> CoreInfo:
    """Read and validate ``registry:1/info``; the one place that parses it."""
    message = conn.request(f"{REGISTRY}/info", timeout=timeout)
    return parse_core_info(message.body)


def probe_core(host: str, port: int, *, timeout: float = 5.0) -> CoreInfo:
    """Read ``registry:1/info`` without registering. Proves reachability, needs no token."""
    conn = MooConnection(core_url(host, port), connect_timeout=timeout)
    try:
        return read_info(conn, timeout=timeout)
    finally:
        conn.close()


def _register(
    conn: MooConnection,
    *,
    core_id: str,
    token: str | None,
    host: str,
    port: int,
    timeout: float,
    register_timeout: float | None,
    on_waiting: WaitingHandler | None,
    allow_pairing: bool,
) -> MooMessage:
    """Send the registration request and turn every refusal into an AuthError."""
    body = extension_body(token)
    try:
        registered = conn.request(
            f"{REGISTRY}/register",
            body,
            timeout=register_timeout if register_timeout is not None else timeout,
            on_continue=on_waiting,
            complete_on=REGISTER_RESULTS,
        )
    except RoonTimeout as exc:
        if allow_pairing and not token:
            waited = register_timeout if register_timeout is not None else timeout
            raise AuthError(
                f"pairing timed out after {waited:g} seconds waiting for the Enable tap in Roon",
                hint=(
                    "run `roonctl pair` again to reopen the pairing window, or give it longer "
                    "with `roonctl pair --wait 300`"
                ),
                code="pairing_timeout",
                details={"core_id": core_id, "waited_seconds": waited},
            ) from exc
        hint = "run `roonctl pair` and tap Enable for the roonctl extension in Roon"
        if token:
            hint = (
                "the Core ignored the stored token: remove the roonctl authorization in "
                "Roon > Settings > Extensions, then run `roonctl pair` again"
            )
        if not allow_pairing:
            raise AuthError(
                "the Core did not finish authorization",
                hint=hint,
                code="auth_timeout",
                details={"core_id": core_id, "host": host, "port": port},
            ) from exc
        raise AuthError(
            "timed out waiting for the Enable tap in Roon",
            hint=hint,
            code="pairing_timeout",
            details={"core_id": core_id},
        ) from exc
    if registered.name != "Registered":
        message = registered.body.get("message") if isinstance(registered.body, Mapping) else None
        raise AuthError(
            message if isinstance(message, str) and message else f"the Core refused registration: {registered.name}",
            hint="if the token was revoked, run `roonctl pair` again",
            code="auth_refused",
            details={"core_id": core_id, "response": registered.name},
        )
    return registered


class RoonClient:
    """A registered connection, with one service object per Roon service."""

    def __init__(self, conn: MooConnection, session: CoreSession, *, timeout: float) -> None:
        self.conn = conn
        self.session = session
        self.timeout = timeout
        self.transport = TransportService(conn, timeout)
        self.browse = BrowseService(conn, timeout)
        self.images = ImageService(conn, timeout)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> RoonClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @classmethod
    def connect(
        cls,
        host: str,
        port: int,
        *,
        tokens: TokenStore | None = None,
        timeout: float = 10.0,
        register_timeout: float | None = None,
        on_waiting: WaitingHandler | None = None,
        allow_pairing: bool = False,
        deadline: float | None = None,
        expected_core_id: str | None = None,
    ) -> RoonClient:
        """Register with the Core, retrying when another process takes the socket.

        Roon keeps one live registration per extension id: a second process's
        registration closes the first socket, and a process that reconnects can close
        the second. The handshake is therefore retried on ``connect_closed`` so the
        command that was asked for wins instead of reporting a dead connection; a
        ``watch`` it displaces reports ``connection_lost`` and reconnects, which is the
        documented limit. Auth and protocol failures are never retried.
        """
        attempt = 0
        while True:
            try:
                return cls._connect_once(
                    host,
                    port,
                    tokens=tokens,
                    timeout=timeout,
                    register_timeout=register_timeout,
                    on_waiting=on_waiting,
                    allow_pairing=allow_pairing,
                    deadline=deadline,
                    expected_core_id=expected_core_id,
                )
            except ConnectError as exc:
                attempt += 1
                if exc.code != "connect_closed" or attempt >= REGISTER_ATTEMPTS:
                    raise
                delay = min(REGISTER_RETRY_DELAY * (2 ** (attempt - 1)), 1.0)
                if deadline is not None and time.monotonic() + delay >= deadline:
                    raise
                time.sleep(delay)

    @classmethod
    def _connect_once(
        cls,
        host: str,
        port: int,
        *,
        tokens: TokenStore | None = None,
        timeout: float = 10.0,
        register_timeout: float | None = None,
        on_waiting: WaitingHandler | None = None,
        allow_pairing: bool = False,
        deadline: float | None = None,
        expected_core_id: str | None = None,
    ) -> RoonClient:
        """One registration attempt: connect, read the info, register."""
        conn = MooConnection(core_url(host, port), connect_timeout=min(timeout, 5.0))
        conn.set_deadline(deadline)
        try:
            info = read_info(conn, timeout=timeout)
            core_id = require_str(info, "core_id", "registry info")
            if expected_core_id is not None and core_id != expected_core_id:
                raise ConnectError(
                    f"{host}:{port} is not the Core roonctl expected",
                    hint="run `roonctl discover` and check the Core's address, then retry",
                    code="core_mismatch",
                    details={"expected": expected_core_id, "reported": core_id, "host": host, "port": port},
                )
            core_name = str(info.get("display_name") or core_id)
            core_version = str(info.get("display_version") or "unknown")
            token = tokens.get(core_id) if tokens is not None else None
            registered = _register(
                conn,
                core_id=core_id,
                token=token,
                host=host,
                port=port,
                timeout=timeout,
                register_timeout=register_timeout,
                on_waiting=on_waiting,
                allow_pairing=allow_pairing,
            )
            registered_body = as_mapping(registered.body, "register response")
            new_token = registered_body.get("token")
            if isinstance(new_token, str) and new_token and tokens is not None:
                tokens.set(core_id, new_token)
            return cls(
                conn,
                CoreSession(
                    core_id=core_id,
                    display_name=core_name,
                    display_version=core_version,
                    host=host,
                    port=port,
                    url=core_url(host, port),
                    authorized=True,
                ),
                timeout=timeout,
            )
        except BaseException:
            # One cleanup path: whatever went wrong, the socket must not leak.
            conn.close()
            raise

    def zones(self) -> list[Zone]:
        return self.transport.get_zones()

    def outputs(self) -> list[Output]:
        return self.transport.get_outputs()
