"""Property tests for the MOO codec: every frame we write comes back, garbage never hangs.

The codec is the one place where arbitrary bytes become data, so it is fuzzed instead of
sampled: hypothesis generates JSON bodies for the round trips and arbitrary byte strings
for the parser. A malformed frame must always surface as ProtocolError (exit code 10),
never as an internal error, a ValueError or a wait for a reply that cannot come.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from roonctl.errors import ProtocolError
from roonctl.moo import MooMessage, encode_complete, encode_continue, encode_request, parse_message

JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False) | st.text(),
    lambda child: st.lists(child, max_size=4) | st.dictionaries(st.text(max_size=12), child, max_size=4),
    max_leaves=10,
)


SERVICE_NAMES = st.from_regex(r"[a-z][a-z0-9_.]{0,24}/[a-z][a-z0-9_]{0,24}", fullmatch=True)


@settings(max_examples=150, deadline=2000)
@given(SERVICE_NAMES, st.integers(min_value=0, max_value=2**31 - 1), JSON_VALUES)
def test_requests_round_trip(name: str, request_id: int, body: object) -> None:
    message = parse_message(encode_request(name, request_id, body))
    assert message.verb == "REQUEST"
    assert message.name == name
    assert message.request_id == request_id
    assert message.body == body


@settings(max_examples=100, deadline=2000)
@given(st.integers(min_value=0, max_value=2**31 - 1), SERVICE_NAMES, JSON_VALUES)
def test_complete_and_continue_round_trip(request_id: int, name: str, body: object) -> None:
    for encoded in (encode_complete(request_id, name, body), encode_continue(request_id, name, body)):
        message = parse_message(encoded)
        assert message.request_id == request_id
        assert message.body == body


@settings(max_examples=300, deadline=2000)
@given(st.one_of(st.binary(max_size=200), st.text(max_size=200)))
def test_arbitrary_input_is_a_message_or_a_protocol_error(payload: bytes | str) -> None:
    try:
        message = parse_message(payload)
    except ProtocolError:
        return
    assert isinstance(message, MooMessage)
    json.dumps({"verb": message.verb, "name": message.name, "id": message.request_id})


@settings(max_examples=200, deadline=2000)
@given(st.binary(min_size=1, max_size=80))
def test_a_truncated_body_is_always_rejected(payload: bytes) -> None:
    text = f"MOO/1 COMPLETE Success\r\nRequest-Id: 7\r\nContent-Length: {len(payload) + 20}\r\n\r\n".encode() + payload
    with pytest.raises(ProtocolError) as info:
        parse_message(text)
    message = str(info.value)
    assert "Content-Length" in message or "shorter" in message or "body" in message
