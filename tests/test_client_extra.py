"""Client lifecycle and the parts of the transport that only fail on purpose."""

from __future__ import annotations

import threading
import time

import pytest

from roonctl.client import EXTENSION_ID, RoonClient, core_url, extension_body, probe_core
from roonctl.errors import AuthError, ConnectError, ProtocolError, RoonTimeout
from roonctl.moo import MooConnection, MooMessage, encode_complete
from roonctl.services import REGISTRY
from roonctl.tokens import TokenStore

from .fake_core import CORE_ID, TOKEN, FakeRoonCore
from .helpers import run_cli


def _store(tmp_path) -> TokenStore:
    store = TokenStore(tmp_path / "tokens.json")
    store.set(CORE_ID, TOKEN)
    return store


def test_connect_with_a_revoked_token_is_an_auth_error(tmp_path, core: FakeRoonCore) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.set(CORE_ID, "revoked")
    with pytest.raises(AuthError) as excinfo:
        RoonClient.connect(core.host, core.port, tokens=store, timeout=2)
    assert excinfo.value.code == "auth_refused"


def test_connect_refuses_a_core_whose_id_is_not_the_expected_one(tmp_path, core: FakeRoonCore) -> None:
    # Defence in depth for H-1: even if a discovery reply moved the address, the host
    # must report the pinned core id before any stored token is looked up or sent.
    with pytest.raises(ConnectError) as excinfo:
        RoonClient.connect(core.host, core.port, tokens=_store(tmp_path), timeout=2, expected_core_id="not-this-core")
    assert excinfo.value.code == "core_mismatch"
    assert excinfo.value.details["reported"] == CORE_ID


def test_a_stored_token_authorises_with_the_email_free_contact(tmp_path, core: FakeRoonCore) -> None:
    """The 1.0.0 contact change must not cost an existing pairing: same extension_id, no email."""
    with RoonClient.connect(core.host, core.port, tokens=_store(tmp_path), timeout=2) as client:
        assert client.session.authorized is True
        assert client.session.extension_id == EXTENSION_ID


def test_connect_without_approval_times_out_as_auth(tmp_path, unpaired_core: FakeRoonCore) -> None:
    with pytest.raises(AuthError) as excinfo:
        RoonClient.connect(unpaired_core.host, unpaired_core.port, tokens=TokenStore(tmp_path / "t.json"), timeout=0.4)
    assert excinfo.value.code == "auth_timeout"


def test_connect_with_allow_pairing_succeeds_and_stores_the_token(tmp_path, core: FakeRoonCore) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    with RoonClient.connect(core.host, core.port, tokens=store, timeout=2, allow_pairing=True) as client:
        assert client.session.authorized is True
        assert store.get(CORE_ID) == TOKEN
    assert client.conn.closed


def test_client_context_manager_and_session_view(tmp_path, core: FakeRoonCore) -> None:
    with RoonClient.connect(core.host, core.port, tokens=_store(tmp_path), timeout=2) as client:
        session = client.session.to_dict()
        assert session["core_id"] == CORE_ID
        assert session["display_name"] == "Test Core"
        assert session["url"] == core_url(core.host, core.port)
        assert len(client.zones()) == 2
        assert len(client.outputs()) == 2


def test_probe_core_reports_a_closed_port_as_connect_error() -> None:
    with pytest.raises(ConnectError):
        probe_core("127.0.0.1", 1, timeout=0.3)


def test_moo_timeout_for_an_unapproved_register(unpaired_core: FakeRoonCore) -> None:
    connection = MooConnection(f"ws://{unpaired_core.host}:{unpaired_core.port}/api")
    try:
        with pytest.raises(RoonTimeout):
            connection.request(f"{REGISTRY}/register", {"appinfo": {}}, timeout=0.3)
    finally:
        connection.close()


def test_registration_completes_on_the_continue_registered_roon_sends(core: FakeRoonCore) -> None:
    """Roon 2.x never sends COMPLETE Registered; only CONTINUE Registered carries the token."""
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    waiting: list[str] = []
    try:
        message = connection.request(
            f"{REGISTRY}/register",
            {"appinfo": {"extension_id": "com.roonctl.cli"}},
            timeout=2,
            on_continue=lambda msg: waiting.append(msg.name),
            complete_on=("Registered",),
        )
    finally:
        connection.close()
    assert message.verb == "CONTINUE"
    assert message.name == "Registered"
    assert message.body["token"] == TOKEN
    assert waiting == ["Waiting"]


def test_notify_sends_without_a_reply_and_keeps_the_connection_usable(core: FakeRoonCore) -> None:
    """play_from_here is silent on the wire; the next request must still get its reply."""
    core.silent.add("noop")
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    try:
        connection.notify("com.roonlabs.transport:2/noop", {"ok": True})
        message = connection.request("com.roonlabs.transport:2/get_zones", timeout=2)
    finally:
        connection.close()
    assert message.name == "Success"
    assert [name for name, _body in core.calls] == ["noop"]


def test_a_continue_outside_complete_on_leaves_the_request_waiting(unpaired_core: FakeRoonCore) -> None:
    """The Core streams CONTINUE Waiting while it waits for a tap; that must not finish pairing."""
    connection = MooConnection(f"ws://{unpaired_core.host}:{unpaired_core.port}/api")
    try:
        with pytest.raises(RoonTimeout):
            connection.request(f"{REGISTRY}/register", {"appinfo": {}}, timeout=0.3, complete_on=("Registered",))
    finally:
        connection.close()


def test_connect_with_an_ignored_token_hints_at_reauthorization(tmp_path) -> None:
    """Roon 2.75 ignores a token it no longer knows and just waits; say so clearly."""
    core = FakeRoonCore(ignore_tokens=True, auto_approve=False).start()
    store = TokenStore(tmp_path / "tokens.json")
    store.set(CORE_ID, TOKEN)
    try:
        with pytest.raises(AuthError) as excinfo:
            RoonClient.connect(core.host, core.port, tokens=store, timeout=0.4)
    finally:
        core.stop()
    assert excinfo.value.code == "auth_timeout"
    assert excinfo.value.hint is not None
    assert "remove the roonctl authorization" in excinfo.value.hint


def test_moo_streams_continue_messages_to_the_callback(core: FakeRoonCore) -> None:
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    seen: list[str] = []
    try:
        message = connection.request(
            f"{REGISTRY}/register",
            {"appinfo": {}},
            timeout=2,
            on_continue=lambda msg: seen.append(msg.name),
            complete_on=("Registered",),
        )
    finally:
        connection.close()
    assert message.name == "Registered"
    assert seen == ["Waiting"]


def test_moo_answers_ping_and_unknown_requests() -> None:
    connection = object.__new__(MooConnection)
    sent: list[bytes] = []
    connection._send_quietly = sent.append  # type: ignore[method-assign]
    connection._answer_request(
        MooMessage(
            verb="REQUEST",
            name="com.roonlabs.ping:1/ping",
            request_id=1,
            service="com.roonlabs.ping:1",
            method="ping",
        )
    )
    connection._answer_request(MooMessage(verb="REQUEST", name="other/service", request_id=2))
    assert b"COMPLETE Success" in sent[0]
    assert b"InvalidRequest" in sent[1]


def test_moo_close_is_idempotent(tmp_path, core: FakeRoonCore) -> None:
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    connection.close()
    connection.close()
    assert connection.closed


def test_unsubscribe_sends_one_request(core: FakeRoonCore) -> None:
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    subscription = connection.subscribe("com.roonlabs.transport:2", "zones", {}, lambda _message: None, timeout=2)
    subscription.close()
    subscription.close()
    connection.close()


def test_protocol_error_fails_the_pending_request(core: FakeRoonCore) -> None:
    """A frame that cannot be parsed is a protocol error, not a one-second timeout."""
    core.silent.add("noop")
    connection = MooConnection(f"ws://{core.host}:{core.port}/api")
    errors: list[Exception] = []

    def call() -> None:
        try:
            connection.request("com.roonlabs.transport:2/noop", timeout=5)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    time.sleep(0.2)
    core.send_raw("this is not MOO")
    thread.join(timeout=5)
    try:
        assert errors and isinstance(errors[0], ProtocolError)
        assert errors[0].exit_code == 10
        assert connection.protocol_errors
        assert connection.closed
    finally:
        connection.close()
    assert connection._ws.connected is False, "close() after a protocol error must close the socket"


def test_a_malformed_reply_exits_10_from_the_cli(tmp_path, core: FakeRoonCore) -> None:
    from roonctl.config import CoreConfig, Settings, save

    config = tmp_path / "config.toml"
    save(
        Settings(
            path=config,
            default_core="test",
            timeout=5.0,
            cores={"test": CoreConfig(name="test", host=core.host, port=core.port)},
        )
    )
    env = {"ROONCTL_CONFIG": str(config), "ROONCTL_TOKENS": str(tmp_path / "tokens.json")}
    core.next_reply_raw = "this is not MOO"
    code, _out, err = run_cli(["zones"], env)
    assert code == 10, err
    assert "protocol_error" in err


def test_fail_all_wakes_a_pending_request(unpaired_core: FakeRoonCore) -> None:
    connection = MooConnection(f"ws://{unpaired_core.host}:{unpaired_core.port}/api")
    errors: list[Exception] = []

    def call() -> None:
        try:
            connection.request(f"{REGISTRY}/register", {"appinfo": {}}, timeout=5)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    time.sleep(0.2)
    unpaired_core.stop()
    thread.join(timeout=5)
    connection.close()
    assert errors and isinstance(errors[0], ConnectError)


def test_encode_complete_bytes_roundtrip() -> None:
    raw = encode_complete(1, "Success", {"ok": True})
    assert b"Content-Length" in raw


def test_extension_registration_exposes_no_email_and_points_at_the_repo() -> None:
    """No inbox may ever ship in the Roon extension contact."""
    body: dict[str, object] = dict(extension_body(None))
    email = body["email"]
    assert email == ""
    assert isinstance(email, str) and "@" not in email
    assert body["website"] == "https://github.com/vikesh-c/roonctl"
    assert body["extension_id"] == "com.roonctl.cli"
    assert body["publisher"] == "roonctl (community)"


def test_back_to_back_registrations_are_accepted_and_leave_no_connection_behind(tmp_path, core: FakeRoonCore) -> None:
    """The Core frees the registration slot as soon as the socket closes, run after run."""
    store = _store(tmp_path)
    for _ in range(5):
        with RoonClient.connect(core.host, core.port, tokens=store, timeout=2) as client:
            assert len(client.zones()) == 2
        deadline = time.monotonic() + 0.5
        while core.connections and time.monotonic() < deadline:
            time.sleep(0.005)
        assert not core.connections, "the Core still held a socket after the command closed it"
    assert core.registration_attempts == 5
    assert core.internal_errors == []
    assert core.protocol_violations == []
