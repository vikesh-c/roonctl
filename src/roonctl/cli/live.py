"""``roonctl watch``: a long-lived NDJSON stream of real Core events.

Unlike every other command, watch always emits NDJSON, even on a TTY, because its
primary consumer is a program reading line by line.
"""

from __future__ import annotations

import time

import click

from ..client import RoonClient
from ..models import WatchEvent
from ..render import json_text
from ..watch import WatchOptions, watch
from . import State


@click.command()
@click.option("--queue", "include_queue", is_flag=True, help="Also stream the zone's queue changes.")
@click.option("--outputs", "include_outputs", is_flag=True, help="Also stream output (volume/mute) changes.")
@click.option("--max-events", type=click.IntRange(1, 100000), default=None, help="Stop after N events.")
@click.option("--duration", type=click.FloatRange(min=0.1), default=None, help="Stop after N seconds.")
@click.option(
    "--heartbeat",
    type=click.FloatRange(min=0),
    default=30.0,
    show_default=True,
    help="Seconds between heartbeat events; 0 disables.",
)
@click.option(
    "--keepalive",
    type=click.FloatRange(min=0),
    default=5.0,
    show_default=True,
    help="Seconds of silence before pinging the Core; two unanswered pings mean the connection is lost. 0 disables.",
)
@click.option(
    "--ping-timeout",
    type=click.FloatRange(min=0.1),
    default=2.0,
    show_default=True,
    help="Seconds to wait for a keepalive ping before counting it as unanswered.",
)
@click.option("--reconnect/--no-reconnect", default=True, show_default=True, help="Reconnect after a lost Core.")
@click.option(
    "--reconnect-attempts",
    type=click.IntRange(0, 60),
    default=3,
    show_default=True,
    help="Consecutive reconnect attempts before the stream ends with exit 3.",
)
@click.option("--no-seek", is_flag=True, help="Suppress high-frequency seek events.")
@click.pass_obj
def watch_command(
    state: State,
    include_queue: bool,
    include_outputs: bool,
    max_events: int | None,
    duration: float | None,
    heartbeat: float,
    keepalive: float,
    ping_timeout: float,
    reconnect: bool,
    reconnect_attempts: int,
    no_seek: bool,
) -> None:
    """Stream zone, seek, queue and output events as NDJSON until stopped."""
    client = state.client()

    def emit_event(event: WatchEvent) -> None:
        click.echo(json_text(event))

    def reconnect_client(budget: float) -> RoonClient:
        # The old socket is dead; ask State for a fresh registered connection whose
        # whole handshake must finish inside the liveness window watch allows.
        state.close()
        return state.client(timeout=budget, deadline=time.monotonic() + budget)

    options = WatchOptions(
        zone_query=state.zone_query,
        include_queue=include_queue,
        include_outputs=include_outputs,
        include_seek=not no_seek,
        max_events=max_events,
        duration=duration,
        heartbeat=heartbeat,
        keepalive=keepalive,
        ping_timeout=ping_timeout,
        reconnect=reconnect,
        reconnect_attempts=reconnect_attempts,
        reconnect_factory=reconnect_client if reconnect else None,
    )
    code = watch(client, options, emit_event)
    if code:
        raise click.exceptions.Exit(code)


watch_command.name = "watch"

from . import app  # noqa: E402

app.add_command(watch_command, name="watch")
