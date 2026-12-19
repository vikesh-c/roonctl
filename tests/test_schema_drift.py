"""Every JSON object roonctl emits must satisfy its published schema.

The schemas are the contract agents read; a schema that nothing validates is a comment,
not a contract. These tests drive the real CLI against the fake Core and validate the
exact bytes that reach stdout.
"""

from __future__ import annotations

import json

import jsonschema
import pytest

from roonctl.discovery import Discovery
from roonctl.schemas import SCHEMAS
from roonctl.sood import CoreAnnouncement
from roonctl.spec import COMMANDS

from .command_cases import CASES, GROUPS, TRACKS, case_world
from .fake_core import FakeRoonCore
from .helpers import json_out, run_cli


def _check(name: str, data: object) -> None:
    schema = SCHEMAS[name]
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(data, schema, format_checker=None)


def _paired_json(args: list[str], env: dict[str, str], schema: str) -> object:
    code, data, err = json_out(args, env)
    assert code == 0, err
    _check(schema, data)
    return data


def test_every_command_output_has_a_schema() -> None:
    outputs = {spec.output for spec in COMMANDS.values()}
    assert outputs <= set(SCHEMAS), f"missing schemas: {sorted(outputs - set(SCHEMAS))}"


def test_the_error_object_schema_is_published(paired: dict[str, str]) -> None:
    data = _paired_json(["schema", "error"], paired, "schema")
    assert data["name"] == "error"
    jsonschema.validate(
        {"code": "not_found", "message": "nothing matched", "exit_code": 5},
        data["schema"],
    )
    jsonschema.validate(
        {
            "code": "queue_item_not_found",
            "message": "Zone One has no queue item 2",
            "exit_code": 5,
            "hint": "run `roonctl queue`",
            "details": {"valid_ids": [11, 12]},
        },
        data["schema"],
    )


def test_real_error_output_matches_the_published_schema(paired: dict[str, str]) -> None:
    cases = [
        (["play-from-here", "2", "--zone", "Zone One"], 5),
        (["zones", "--zone", "No Such Zone"], 5),
        (["play-from-here", "--zone", "Zone One"], 2),
        (["browse", "--hierarchy", "nope"], 9),
    ]
    for args, expected in cases:
        code, _out, err = run_cli(args, paired)
        assert code == expected, (args, err)
        document = json.loads(err)
        assert set(document) == {"error"}
        _check("error", document["error"])
        assert document["error"]["exit_code"] == expected


def test_every_command_has_a_schema_case() -> None:
    missing = set(COMMANDS) - GROUPS - set(CASES)
    assert not missing, f"commands with no schema case: {sorted(missing)}"
    extra = set(CASES) - set(COMMANDS)
    assert not extra, f"schema cases for unknown commands: {sorted(extra)}"


@pytest.mark.parametrize("command", sorted(CASES))
def test_every_command_output_matches_its_schema(
    command: str, paired: dict[str, str], core: FakeRoonCore, tmp_path, monkeypatch
) -> None:
    """Run the command against the fake Core and validate the exact bytes on stdout."""
    if command == "discover":
        from roonctl import discovery as discovery_module

        report = Discovery(
            cores=[
                CoreAnnouncement(
                    host="10.0.0.5",
                    port=9330,
                    display_name="Core",
                    display_version="2.75",
                    http_port=9100,
                )
            ],
            sources={"10.0.0.5:9330": ["multicast/broadcast"]},
            interfaces=[],
            tailscale_peers=[],
            duration_ms=5,
            hosts_scanned=0,
        )
        monkeypatch.setattr(discovery_module, "probe", lambda _wait, **_kwargs: report)
    steps = [[part.replace("{tmp}", str(tmp_path)) for part in step] for step in CASES[command]]
    data: object = None
    with case_world(command, core):
        for step in steps:
            if command == "watch":
                code, out, err = run_cli(step, paired)
                lines = [line for line in out.splitlines() if line.strip()]
                data = json.loads(lines[-1]) if lines else None
            else:
                code, data, err = json_out(step, paired)
            assert code == 0, f"{command}: {err}"
    _check(COMMANDS[command].output, data)


def test_read_command_shapes(paired: dict[str, str]) -> None:
    _paired_json(["zones"], paired, "zone_list")
    _paired_json(["outputs"], paired, "output_list")
    _paired_json(["now", "--zone", "Zone One"], paired, "now")
    _paired_json(["queue", "--zone", "Zone One"], paired, "queue")
    _paired_json(["browse"], paired, "browse")
    _paired_json(["browse", "Library", "Albums"], paired, "browse")
    _paired_json(["search", "test"], paired, "browse")
    _paired_json(["albums"], paired, "browse")
    _paired_json(["--dry-run", "play", "--zone", "Zone One", "Library", "Albums", "Test Album"], paired, "play")
    _paired_json(["play", "--zone", "Zone One", "Library", "Albums", "Test Album"], paired, "play")
    _paired_json(["--dry-run", "play-all", "--zone", "Zone One", *TRACKS], paired, "play_all")
    _paired_json(["play-all", "--zone", "Zone One", *TRACKS], paired, "play_all")


def test_control_command_shapes(paired: dict[str, str], tmp_path) -> None:
    _paired_json(["volume", "--zone", "Zone One", "--set", "60"], paired, "volume")
    _paired_json(["volume", "--zone", "Zone One"], paired, "volume")
    _paired_json(["--dry-run", "pause", "--zone", "Zone One"], paired, "action_result")
    _paired_json(["mute", "toggle", "--zone", "Zone One"], paired, "action_result")
    _paired_json(["shuffle", "toggle", "--zone", "Zone One"], paired, "action_result")
    _paired_json(["seek", "--zone", "Zone One", "--to", "90"], paired, "action_result")
    _paired_json(["image", "--key", "img-kob", "--out", str(tmp_path / "cover.jpg")], paired, "image")


def test_admin_command_shapes(paired: dict[str, str], monkeypatch) -> None:
    from roonctl import discovery as discovery_module

    _paired_json(["status"], paired, "status")
    _paired_json(["config", "show"], paired, "config")
    _paired_json(["commands"], paired, "commands")
    _paired_json(["schema", "zone_list"], paired, "schema")
    _paired_json(["--dry-run", "pair"], paired, "pair")
    _paired_json(["skill", "show"], paired, "skill")
    _paired_json(["skill", "targets"], paired, "skill")

    report = Discovery(
        cores=[
            CoreAnnouncement(
                host="10.0.0.5",
                port=9330,
                display_name="Core",
                display_version="2.75",
                http_port=9100,
            )
        ],
        sources={"10.0.0.5:9330": ["multicast/broadcast"]},
        interfaces=[],
        tailscale_peers=[],
        duration_ms=5,
        hosts_scanned=0,
    )
    monkeypatch.setattr(discovery_module, "probe", lambda _wait, **_kwargs: report)
    _paired_json(["discover", "--wait", "0.2"], paired, "discover")


def test_watch_events_validate(paired: dict[str, str], core: FakeRoonCore) -> None:
    code, out, err = run_cli(["watch", "--duration", "0.6", "--heartbeat", "0.2"], paired)
    assert code == 0, err
    events = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert events and events[-1]["event"] == "end"
    for event in events:
        _check("watch_event", event)


def test_compact_and_terse_outputs_still_match_their_schemas(paired: dict[str, str]) -> None:
    for args, schema in (
        (["zones", "--json", "--compact"], "zone_list"),
        (["zones", "--json", "--terse", "--compact"], "zone_list"),
        (["browse", "--json", "--compact"], "browse"),
        (["browse", "--json", "--terse", "--compact"], "browse"),
    ):
        _paired_json(args, paired, schema)
