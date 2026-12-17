"""State-changing commands: transport, volume, grouping, queue navigation.

Every one of them supports ``--dry-run`` and prints what it *would* do. Each command
opens a connection, acts, verifies by re-reading the touched state where the API
allows it, and exits, so agents never leave a socket or a half-applied change behind.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import click

from ..browsing import (
    PlayOutcome,
    SearchPlan,
    execute_search_plan,
    find_item,
    plan_search_action,
    play_item,
    run_action,
)
from ..client import RoonClient
from ..errors import NotFoundError, UnsupportedError, UsageError
from ..filters import ItemSelector
from ..models import Output, QueueItem, Zone
from ..render import human_play, human_volume
from ..resolve import ResolvedZone, fold_name, outputs_for_zone, resolve_output, resolve_zone
from ..verify import (
    full_queue,
    play_shows,
    queue_grew,
    queue_holds,
    wait_for_effect,
    zone_now,
)
from ..volume import (
    VolumePlan,
    plan_absolute,
    plan_raw,
    plan_relative,
    plan_step,
    volume_capable,
    volume_view,
)
from . import State, action_payload, app, emit
from .filteropts import FilterOptions, filter_options

SEARCH_TYPES = click.Choice(["album", "artist", "track", "playlist"], case_sensitive=False)
SEARCH_TYPE_HELP = "Search within Albums, Artists, Tracks or Playlists."

# After an action, read the zone back until it shows the effect. The queue read and
# the polling live in verify.py, shared with play-all; leaving these at None defers
# to verify.VERIFY_TIMEOUT and verify.VERIFY_POLL when the wait runs, so a test can
# shorten the window on either module.
SEARCH_VERIFY_TIMEOUT: float | None = None
SEARCH_VERIFY_POLL: float | None = None
QUEUE_ACTIONS = {"queue", "add next"}
# Roon's change_settings takes ``loop: "next"`` to mean "advance one step", and the
# zone never reports a ``next`` mode. roonctl resolves the step itself so it can name
# and verify the mode it set; this is the order Roon 2.75 advances in.
NEXT_LOOP = {"disabled": "loop", "loop": "loop_one", "loop_one": "disabled"}


def _connected(state: State) -> tuple[RoonClient, ResolvedZone, list[Output]]:
    client = state.client()
    resolved, outputs = state.zone(client)
    return client, resolved, outputs


def _maybe_emit_dry(state: State, payload: dict[str, object]) -> bool:
    if not state.dry_run:
        return False
    emit(state, payload)
    return True


def _looks_like_key(item_key: str | None, path: Sequence[str]) -> str:
    if item_key:
        if path:
            raise UsageError(
                "pass a browse path or --item-key, not both",
                hint="an item_key already names the item",
                code="ambiguous_target",
            )
        return item_key
    if not path:
        raise UsageError(
            "pass a browse path or --item-key",
            hint='roonctl play Library Albums "Test Album"',
        )
    return ""


def _resolve_item(
    state: State,
    client: RoonClient,
    zone: ResolvedZone,
    path: Sequence[str],
    item_key: str | None,
    selector: ItemSelector | None = None,
    warnings: list[str] | None = None,
) -> tuple[str, str | None, str]:
    key = _looks_like_key(item_key, path)
    if key:
        return key, None, "browse"
    item = find_item(client.browse, path, zone_or_output_id=zone.zone_id, selector=selector, warnings=warnings)
    resolved = item.get("item_key")
    if not resolved:
        raise NotFoundError("item_not_selectable", f"{item.get('title')!r} has no item_key")
    hint = item.get("hint")
    return resolved, hint if isinstance(hint, str) else None, "browse"


def _selector(
    *,
    filters: FilterOptions,
    index: int | None = None,
    item_key: str | None = None,
    search_query: str | None = None,
) -> ItemSelector:
    item_filter = filters.build()
    if (item_filter.active or index is not None) and search_query is not None:
        raise UsageError(
            "--match/--exclude/--index apply to a browse path, not --search",
            hint="browse to the list instead, or narrow the search text",
            code="invalid_filter",
        )
    if index is not None and item_key is not None:
        raise UsageError(
            "--index cannot be combined with --item-key",
            hint="--index picks a position in a browse level; an item_key already names one item",
            code="invalid_filter",
        )
    if item_filter.active and item_key is not None:
        raise UsageError(
            "--match/--exclude apply to a browse level, not --item-key",
            hint="drop the filters, or drop --item-key and filter a path instead",
            code="invalid_filter",
        )
    return ItemSelector(item_filter=item_filter, index=index)


def _verify_action_effect(
    client: RoonClient,
    zone: ResolvedZone,
    *,
    action: str,
    item_title: str,
    leaf: bool,
    before: Zone,
) -> None:
    """Fail unless the Core's zone shows the effect the action promised.

    Every route that resolved an item (a search plan or a browse path/item key) ends
    here: the selected action is not proof by itself, so the zone is read back. A play
    must name the item when the item is a leaf, a queue action must grow the queue, and
    radio only has to start. An action this command does not model has nothing to
    assert.
    """
    folded = fold_name(action)
    started_at = int(before.get("queue_items_remaining") or 0)

    def check(current: Zone, queue: Callable[[], list[str] | None]) -> str | None:
        if folded in QUEUE_ACTIONS:
            missing = queue_grew(current, before_remaining=started_at, minimum=1)
            if missing is not None:
                return missing
            return queue_holds(queue(), [item_title]) if leaf else None
        if "radio" in folded:
            return play_shows(current, title=item_title, leaf=False)
        if folded.startswith("play"):
            return play_shows(current, title=item_title, leaf=leaf)
        return None  # an action this command does not model; nothing to assert

    wait_for_effect(
        client,
        zone,
        check,
        action=action,
        planned=[item_title],
        timeout=SEARCH_VERIFY_TIMEOUT,
        poll=SEARCH_VERIFY_POLL,
    )


def _verify_search_effect(
    client: RoonClient,
    zone: ResolvedZone,
    plan: SearchPlan,
    before: Zone,
) -> None:
    """Fail unless the Core's zone shows the effect the plan promised."""
    action = str(plan.action.get("title") or "")
    _verify_action_effect(
        client,
        zone,
        action=action,
        item_title=plan.item_title,
        leaf=plan.leaf,
        before=before,
    )


def _search_outcome(
    state: State,
    client: RoonClient,
    zone: ResolvedZone,
    search_query: str,
    category: str | None,
    action_name: str | None,
) -> PlayOutcome:
    plan = plan_search_action(
        client.browse,
        search_query,
        zone_or_output_id=zone.zone_id,
        category=category,
        action_name=action_name,
    )
    before = zone_now(client, zone.zone_id)
    outcome = execute_search_plan(client.browse, plan, zone_or_output_id=zone.zone_id, dry_run=state.dry_run)
    if not state.dry_run:
        _verify_search_effect(client, zone, plan, before)
    return outcome


def _require_search_for_type(search_query: str | None, category: str | None) -> None:
    if category is not None and search_query is None:
        raise UsageError(
            "--type requires --search",
            hint='roonctl play --zone Office --search "test album" --type album',
        )


def _check_search_args(path: Sequence[str], item_key: str | None, search_query: str | None) -> None:
    if search_query is not None and (item_key or path):
        raise UsageError(
            "pass either --search or a browse path/item_key, not both",
            hint='roonctl play --zone "Office" --search "Test Opener"',
        )


def _play_outcome(state: State, zone: ResolvedZone, outcome: PlayOutcome) -> None:
    data = {"zone": zone.to_dict(), **outcome.to_dict()}
    emit(state, data, lambda _data: human_play(data))


@click.command()
@click.argument("path", nargs=-1)
@click.option("--item-key", default=None, help="Play this item_key directly.")
@click.option(
    "--item-hint",
    type=click.Choice(["list", "action_list", "action"]),
    default=None,
    help="Hint for --item-key; required with --dry-run.",
)
@click.option("--action", "action_name", default=None, help='Play action title, e.g. "Play Now".')
@click.option(
    "--search",
    "search_query",
    default=None,
    help="Search for the item and act on the top result, in one connection.",
)
@click.option("--type", "category", type=SEARCH_TYPES, default=None, help=SEARCH_TYPE_HELP)
@click.option(
    "--index",
    type=click.IntRange(min=0),
    default=None,
    help="Pick this zero-based position from the filtered browse level instead of a title.",
)
@filter_options
@click.pass_obj
def play(
    state: State,
    /,
    path: Sequence[str],
    item_key: str | None,
    item_hint: str | None,
    action_name: str | None,
    search_query: str | None,
    category: str | None,
    index: int | None,
    **filter_values: Any,
) -> None:
    """Play an item by browse path, item_key or search query, choosing a play action."""
    client, zone, _outputs = _connected(state)
    _require_search_for_type(search_query, category)
    _check_search_args(path, item_key, search_query)
    selector = _selector(
        filters=FilterOptions(**filter_values),
        index=index,
        item_key=item_key,
        search_query=search_query,
    )
    if search_query is not None:
        outcome = _search_outcome(state, client, zone, search_query, category, action_name)
    else:
        warnings: list[str] = []
        key, hint, hierarchy = _resolve_item(state, client, zone, path, item_key, selector, warnings)
        before = zone_now(client, zone.zone_id)
        outcome = play_item(
            client.browse,
            key,
            zone_or_output_id=zone.zone_id,
            action_name=action_name,
            dry_run=state.dry_run,
            item_hint=item_hint or hint,
            hierarchy=hierarchy,
        )
        outcome.warnings.extend(warnings)
        if not state.dry_run:
            _verify_action_effect(
                client,
                zone,
                action=outcome.action,
                item_title=outcome.item_title,
                leaf=outcome.leaf,
                before=before,
            )
    _play_outcome(state, zone, outcome)


@click.command(name="play-radio")
@click.argument("path", nargs=-1)
@click.option("--item-key", default=None)
@click.option("--item-hint", type=click.Choice(["list", "action_list", "action"]), default=None)
@click.option(
    "--search",
    "search_query",
    default=None,
    help="Search for the item and start radio from the top result.",
)
@click.option("--type", "category", type=SEARCH_TYPES, default=None, help=SEARCH_TYPE_HELP)
@click.option(
    "--index",
    type=click.IntRange(min=0),
    default=None,
    help="Pick this zero-based position from the filtered browse level instead of a title.",
)
@filter_options
@click.pass_obj
def play_radio(
    state: State,
    /,
    path: Sequence[str],
    item_key: str | None,
    item_hint: str | None,
    search_query: str | None,
    category: str | None,
    index: int | None,
    **filter_values: Any,
) -> None:
    """Start Roon Radio from an item."""
    client, zone, _outputs = _connected(state)
    _require_search_for_type(search_query, category)
    _check_search_args(path, item_key, search_query)
    selector = _selector(
        filters=FilterOptions(**filter_values),
        index=index,
        item_key=item_key,
        search_query=search_query,
    )
    if search_query is not None:
        outcome = _search_outcome(state, client, zone, search_query, category, "Start Radio")
    else:
        warnings: list[str] = []
        key, hint, hierarchy = _resolve_item(state, client, zone, path, item_key, selector, warnings)
        before = zone_now(client, zone.zone_id)
        outcome = play_item(
            client.browse,
            key,
            zone_or_output_id=zone.zone_id,
            action_name="Start Radio",
            dry_run=state.dry_run,
            item_hint=item_hint or hint,
            hierarchy=hierarchy,
        )
        outcome.warnings.extend(warnings)
        if not state.dry_run:
            _verify_action_effect(
                client,
                zone,
                action=outcome.action,
                item_title=outcome.item_title,
                leaf=outcome.leaf,
                before=before,
            )
    _play_outcome(state, zone, outcome)


@click.command()
@click.argument("path", nargs=-1)
@click.option("--item-key", default=None, help="The item to act on.")
@click.option("--action", "action_name", required=True, help='Action title, e.g. "Queue" or "Add Next".')
@click.option(
    "--search",
    "search_query",
    default=None,
    help="Search for the item and act on the top result.",
)
@click.option("--type", "category", type=SEARCH_TYPES, default=None, help=SEARCH_TYPE_HELP)
@click.option(
    "--index",
    type=click.IntRange(min=0),
    default=None,
    help="Pick this zero-based position from the filtered browse level instead of a title.",
)
@filter_options
@click.pass_obj
def action(
    state: State,
    /,
    path: Sequence[str],
    item_key: str | None,
    action_name: str,
    search_query: str | None,
    category: str | None,
    index: int | None,
    **filter_values: Any,
) -> None:
    """Run any named action on an item (queue, add next, start radio, ...)."""
    client, zone, _outputs = _connected(state)
    _require_search_for_type(search_query, category)
    _check_search_args(path, item_key, search_query)
    selector = _selector(
        filters=FilterOptions(**filter_values),
        index=index,
        item_key=item_key,
        search_query=search_query,
    )
    if search_query is not None:
        outcome = _search_outcome(state, client, zone, search_query, category, action_name)
    else:
        warnings: list[str] = []
        key, _hint, hierarchy = _resolve_item(state, client, zone, path, item_key, selector, warnings)
        before = zone_now(client, zone.zone_id)
        outcome = run_action(
            client.browse, key, action_name, zone_or_output_id=zone.zone_id, dry_run=state.dry_run, hierarchy=hierarchy
        )
        outcome.warnings.extend(warnings)
        if not state.dry_run:
            _verify_action_effect(
                client,
                zone,
                action=outcome.action,
                item_title=outcome.item_title,
                leaf=outcome.leaf,
                before=before,
            )
    _play_outcome(state, zone, outcome)


@click.command()
@click.option("--to", "to_seconds", type=float, default=None, help="Absolute position in seconds.")
@click.option("--by", "by_seconds", type=float, default=None, help="Relative seek in seconds.")
@click.pass_obj
def seek(state: State, to_seconds: float | None, by_seconds: float | None) -> None:
    """Seek within the current track, absolutely or relatively.

    Roon accepts any number here and reacts to an out-of-range target by skipping the
    track (a target past the end) or silently clamping to zero (a negative one), so the
    bounds are enforced before the request is sent rather than after.
    """
    if (to_seconds is None) == (by_seconds is None):
        raise UsageError(
            "pass exactly one of --to or --by",
            hint="--to 90 seeks to 1:30; --by -10 rewinds ten seconds",
        )
    client, zone, _outputs = _connected(state)
    track = zone.zone.get("now_playing") or {}
    length = track.get("length")
    if not isinstance(length, (int, float)) or isinstance(length, bool) or length <= 0:
        raise UsageError(
            "the zone has no current track to seek in",
            hint="`roonctl now --zone NAME` shows the current track and its length",
        )
    raw_position = track.get("seek_position")
    if isinstance(raw_position, (int, float)) and not isinstance(raw_position, bool):
        position = float(raw_position)
    else:
        position = 0.0
    how = "absolute" if to_seconds is not None else "relative"
    value = float(to_seconds if to_seconds is not None else by_seconds or 0.0)
    target = value if to_seconds is not None else position + value
    if target < 0 or target > float(length):
        raise UsageError(
            f"{'--to' if to_seconds is not None else '--by'} lands at {target:g}s, "
            f"outside the track (0 to {float(length):g}s)",
            hint="seek within the track; Roon would skip the track instead of seeking",
        )
    payload = action_payload(
        "seek", state, zone, seconds=value, how=how, target_seconds=target, track_length=float(length)
    )
    if not _maybe_emit_dry(state, payload):
        client.transport.seek(zone.zone_id, how, value)
        emit(state, payload)


@click.command()
@click.argument("value", required=False, type=click.Choice(["on", "off", "toggle"]))
@click.pass_obj
def shuffle(state: State, value: str | None) -> None:
    """Turn shuffle on, off, or toggle it."""
    client, zone, _outputs = _connected(state)
    current = bool((zone.zone.get("settings") or {}).get("shuffle"))
    if value is None:
        emit(
            state,
            action_payload("shuffle", state, zone, shuffle=current, before=current),
            lambda _d: f"shuffle {'on' if current else 'off'}",
        )
        return
    target = (not current) if value == "toggle" else value == "on"
    payload = action_payload("shuffle", state, zone, shuffle=target, before=current)
    if not _maybe_emit_dry(state, payload):
        client.transport.change_settings(zone.zone_id, {"shuffle": target})
        emit(state, payload)


@click.command()
@click.argument("value", required=False, type=click.Choice(["disabled", "loop", "loop_one", "next"]))
@click.pass_obj
def loop(state: State, value: str | None) -> None:
    """Show or set the loop mode (disabled, loop, loop_one; next advances one step).

    Roon reports only disabled, loop and loop_one. Its own ``next`` value means
    "cycle to the next mode" rather than a mode to set, so roonctl resolves the step
    itself and then verifies the mode the zone actually reached.
    """
    client, zone, _outputs = _connected(state)
    current = (zone.zone.get("settings") or {}).get("loop")
    if value is None:
        emit(state, action_payload("loop", state, zone, loop=current), lambda _d: f"loop {current or 'disabled'}")
        return
    target = NEXT_LOOP.get(str(current or "")) if value == "next" else value
    if target is None:
        raise UnsupportedError(
            f"the zone reports loop mode {current!r}, so 'next' has no mode to advance to",
            code="loop_next_unsupported",
            hint="pass loop, loop_one or disabled explicitly",
        )
    target_field: dict[str, object] = {"loop": target, "before": current}
    if value == "next":
        target_field["requested"] = "next"
    payload = action_payload("loop", state, zone, **target_field)
    if not _maybe_emit_dry(state, payload):
        client.transport.change_settings(zone.zone_id, {"loop": target})
        wait_for_effect(
            client,
            zone,
            lambda fresh, _lines: (
                None
                if str((fresh.get("settings") or {}).get("loop")) == target
                else f"the zone reports loop {(fresh.get('settings') or {}).get('loop')!r}"
            ),
            action=f"loop {target}",
            planned=[target],
        )
        emit(state, payload)


@click.command(name="auto-radio")
@click.argument("value", required=False, type=click.Choice(["on", "off", "toggle"]))
@click.pass_obj
def auto_radio(state: State, value: str | None) -> None:
    """Turn Roon Radio's automatic continuation on, off, or toggle it."""
    client, zone, _outputs = _connected(state)
    current = bool((zone.zone.get("settings") or {}).get("auto_radio"))
    if value is None:
        emit(
            state,
            action_payload("auto-radio", state, zone, auto_radio=current),
            lambda _d: f"auto-radio {'on' if current else 'off'}",
        )
        return
    target = (not current) if value == "toggle" else value == "on"
    payload = action_payload("auto-radio", state, zone, auto_radio=target, before=current)
    if not _maybe_emit_dry(state, payload):
        client.transport.change_settings(zone.zone_id, {"auto_radio": target})
        emit(state, payload)


def _select_volume_outputs(outputs: Sequence[Output], zone: Zone, output_name: str | None) -> list[Output]:
    in_zone = outputs_for_zone(zone, outputs)
    if output_name:
        chosen, _matched = resolve_output(in_zone, output_name, zone=zone)
        return [chosen]
    capable = volume_capable(in_zone)
    if not capable:
        raise UnsupportedError(
            "no output in this zone has a controllable volume",
            code="volume_unsupported",
            hint="roonctl outputs",
        )
    return capable


@click.command()
@click.option("--set", "absolute_percent", type=click.FloatRange(0, 100), default=None, help="Set volume to a percent.")
@click.option("--by", "relative_percent", type=float, default=None, help="Change volume by a percent.")
@click.option("--step", "steps", type=float, default=None, help="N native volume steps (e.g. +1, -2).")
@click.option("--raw", "raw_value", type=float, default=None, help="Set native volume units.")
@click.option("--output", "output_name", default=None, help="Target one output by name.")
@click.pass_obj
def volume(
    state: State,
    absolute_percent: float | None,
    relative_percent: float | None,
    steps: float | None,
    raw_value: float | None,
    output_name: str | None,
) -> None:
    """Read or change volume: absolute percent, relative percent, native steps or raw units."""
    actions = [value for value in (absolute_percent, relative_percent, steps, raw_value) if value is not None]
    if len(actions) > 1:
        raise UsageError("pass only one of --set, --by, --step, --raw")
    client, zone, outputs = _connected(state)
    targets = _select_volume_outputs(outputs, zone.zone, output_name)

    if not actions:
        read_views = [volume_view(target) for target in targets]
        emit(
            state,
            {"zone": zone.to_dict(), "dry_run": False, "outputs": read_views},
            lambda _d: human_volume(read_views),
        )
        return

    plans: list[VolumePlan] = []
    for target in targets:
        if absolute_percent is not None:
            plans.append(plan_absolute(target, absolute_percent))
        elif relative_percent is not None:
            plans.append(plan_relative(target, relative_percent))
        elif steps is not None:
            plans.append(plan_step(target, steps))
        else:
            plans.append(plan_raw(target, float(raw_value or 0.0)))

    if not state.dry_run:
        for plan in plans:
            client.transport.change_volume(str(plan.output.get("output_id")), plan.how, plan.value)
        refreshed = {str(output.get("output_id")): output for output in client.outputs()}
    else:
        refreshed = {}

    views: list[dict[str, object]] = []
    for plan in plans:
        output_id = str(plan.output.get("output_id"))
        base = refreshed.get(output_id)
        view = dict(volume_view(base)) if base is not None else dict(volume_view(plan.output))
        view["before_percent"] = plan.before_percent
        view["target_percent"] = plan.target_percent
        view["raw_requested"] = plan.value
        views.append(view)
    command = (
        "set"
        if absolute_percent is not None
        else "by"
        if relative_percent is not None
        else "step"
        if steps is not None
        else "raw"
    )
    payload = {"zone": zone.to_dict(), "dry_run": state.dry_run, "command": command, "outputs": views}
    emit(state, payload, lambda _d: human_volume(views))


MUTE_HOWS = {"on": "mute", "off": "unmute"}


def _mute_how(mode: str, current: bool) -> tuple[str, str]:
    """Map the CLI's on/off/toggle to Roon's mute/unmute, reading state for toggle."""
    if mode == "toggle":
        mode = "off" if current else "on"
    return MUTE_HOWS[mode], mode


@click.command()
@click.argument("value", required=False, type=click.Choice(["on", "off", "toggle"]))
@click.option("--all", "all_zones", is_flag=True, help="Mute or unmute every zone.")
@click.option("--output", "output_name", default=None)
@click.pass_obj
def mute(state: State, value: str | None, all_zones: bool, output_name: str | None) -> None:
    """Mute, unmute, or toggle mute; --all covers every mutable zone."""
    client = state.client()
    if all_zones:
        mode = value or "toggle"
        if mode == "toggle":
            capable = [output for output in client.outputs() if volume_capable([output])]
            current = bool(capable) and all(bool((output.get("volume") or {}).get("is_muted")) for output in capable)
        else:
            current = False
        how, resolved = _mute_how(mode, current)
        payload = {
            "command": "mute",
            "dry_run": state.dry_run,
            "scope": "all",
            "target": {"how": how, "mode": resolved},
        }
        if not _maybe_emit_dry(state, payload):
            client.transport.mute_all(how)
            emit(state, payload)
        return
    zone, outputs = state.zone(client)
    targets = _select_volume_outputs(outputs, zone.zone, output_name)
    modes: list[dict[str, object]] = []
    for target in targets:
        current = bool((target.get("volume") or {}).get("is_muted"))
        how, resolved = _mute_how(value or "toggle", current)
        modes.append(
            {
                "output_id": target.get("output_id"),
                "display_name": target.get("display_name"),
                "how": how,
                "mode": resolved,
                "before": current,
            }
        )
    payload = {"command": "mute", "dry_run": state.dry_run, "zone": zone.to_dict(), "target": {"outputs": modes}}
    if not _maybe_emit_dry(state, payload):
        for entry in modes:
            client.transport.mute(str(entry["output_id"]), str(entry["how"]))
        emit(state, payload)


def _single_output(outputs: Sequence[Output], zone: Zone, output_name: str | None) -> Output:
    in_zone = outputs_for_zone(zone, outputs)
    if output_name:
        chosen, _matched = resolve_output(in_zone, output_name, zone=zone)
        return chosen
    if len(in_zone) == 1:
        return in_zone[0]
    names = ", ".join(output.get("display_name", "") for output in in_zone)
    raise UsageError(
        "this zone has several outputs", hint=f"pass --output NAME; outputs: {names}", code="output_required"
    )


def _standby_control_key(target: Output, control_key: str | None) -> str:
    """Roon's toggle_standby needs a control_key; default to the only source control."""
    if control_key:
        return control_key
    controls = target.get("source_controls") or []
    keys = [key for control in controls if (key := control.get("control_key"))]
    name = target.get("display_name") or "this output"
    if len(keys) == 1:
        return keys[0]
    if not keys:
        raise UnsupportedError(
            f"{name!r} exposes no source control",
            code="no_source_control",
            hint="the output reports no source controls, so standby cannot be addressed",
        )
    raise UsageError(
        f"{name!r} exposes several source controls",
        hint="pass --control-key; keys: " + ", ".join(keys),
        code="control_key_required",
    )


def _output_command(name: str, method: str) -> None:
    control_help = (
        "Source-control key; defaults to the output's only source control."
        if method == "toggle_standby"
        else "Source-control key; omit to address all source controls."
    )

    @click.command(name=name)
    @click.option("--output", "output_name", default=None)
    @click.option("--control-key", default=None, help=control_help)
    @click.pass_obj
    def command(state: State, output_name: str | None, control_key: str | None) -> None:
        client, zone, outputs = _connected(state)
        target = _single_output(outputs, zone.zone, output_name)
        if method == "toggle_standby":
            control_key = _standby_control_key(target, control_key)
        payload = action_payload(
            name,
            state,
            zone,
            output={"output_id": target.get("output_id"), "display_name": target.get("display_name")},
            control_key=control_key,
        )
        if _maybe_emit_dry(state, payload):
            return
        sender = getattr(client.transport, method)
        sender(str(target.get("output_id")), control_key)
        emit(state, payload)

    command.__doc__ = f"{name.replace('-', ' ').capitalize()} an output."
    app.add_command(command)


def _ensure_groupable(outputs: Sequence[Output]) -> None:
    """Refuse a pair the Core says cannot be grouped, before sending anything."""
    by_id = {str(output.get("output_id")): output for output in outputs}
    ids = list(by_id)
    for output_id, output in by_id.items():
        allowed = output.get("can_group_with_output_ids")
        if allowed is None:
            continue  # the Core did not report compatibility; let it decide
        peers = set(ids) - {output_id}
        if peers <= set(allowed):
            continue
        names = ", ".join(str(by_id[peer].get("display_name") or peer) for peer in sorted(peers - set(allowed)))
        raise UnsupportedError(
            f"{output.get('display_name')!r} cannot group with {names}",
            code="not_groupable",
            hint="Roon only groups outputs its can_group_with_output_ids lists; try a compatible output",
            details={
                "output_id": output_id,
                "display_name": output.get("display_name"),
                "requested": ids,
                "can_group_with_output_ids": list(allowed),
            },
        )


@click.command()
@click.argument("outputs", nargs=-1, required=True)
@click.pass_obj
def group(state: State, outputs: Sequence[str]) -> None:
    """Group two or more outputs (the first output's queue is kept)."""
    client = state.client()
    all_outputs = client.outputs()
    resolved = [resolve_output(all_outputs, name)[0] for name in outputs]
    unique = {str(output.get("output_id")): output for output in resolved}
    if len(unique) < 2:
        raise UsageError("grouping needs at least two distinct outputs")
    _ensure_groupable(list(unique.values()))
    ids = list(unique)
    payload = {
        "command": "group",
        "dry_run": state.dry_run,
        "target": {"output_ids": ids, "outputs": [dict(value) for value in unique.values()]},
    }
    if not _maybe_emit_dry(state, payload):
        client.transport.group(ids)
        emit(state, payload)


@click.command()
@click.argument("outputs", nargs=-1, required=True)
@click.pass_obj
def ungroup(state: State, outputs: Sequence[str]) -> None:
    """Ungroup outputs that are currently grouped."""
    client = state.client()
    all_outputs = client.outputs()
    resolved = [resolve_output(all_outputs, name)[0] for name in outputs]
    ids = [str(output.get("output_id")) for output in resolved]
    payload = {
        "command": "ungroup",
        "dry_run": state.dry_run,
        "target": {"output_ids": ids, "outputs": [dict(output) for output in resolved]},
    }
    if not _maybe_emit_dry(state, payload):
        client.transport.ungroup(ids)
        emit(state, payload)


@click.command()
@click.option("--from", "from_zone", required=True, help="Source zone name or id.")
@click.option("--to", "to_zone", required=True, help="Destination zone name or id.")
@click.pass_obj
def transfer(state: State, from_zone: str, to_zone: str) -> None:
    """Transfer a zone's queue and playback to another zone."""
    client = state.client()
    zones = client.zones()
    source = resolve_zone(zones, from_zone)
    destination = resolve_zone(zones, to_zone)
    if source.zone_id == destination.zone_id:
        raise UsageError("source and destination are the same zone")
    payload = {
        "command": "transfer",
        "dry_run": state.dry_run,
        "target": {"from": source.to_dict(), "to": destination.to_dict()},
    }
    if not _maybe_emit_dry(state, payload):
        client.transport.transfer(source.zone_id, destination.zone_id)
        emit(state, payload)


def _queue_item_title(item: QueueItem) -> str:
    for lines in (item.get("three_line"), item.get("two_line"), item.get("one_line")):
        if lines and lines.get("line1"):
            return str(lines["line1"])
    return ""


def _play_from_here_target(
    client: RoonClient,
    zone: ResolvedZone,
    queue_item_id: int | None,
    position: int | None,
) -> tuple[int, str]:
    """Resolve and validate the target against the queue before sending anything.

    Roon ignores a `play_from_here` whose `queue_item_id` is not in the queue and
    still answers nothing, so a queue position such as 2 would look like success.
    Reading the whole queue first turns that silent no-op into exit 5 with the valid
    ids, however long the queue is.
    """
    items = full_queue(client, zone.zone)
    ids = [int(item["queue_item_id"]) for item in items]
    if position is not None:
        if position > len(items):
            raise NotFoundError(
                "queue_position_out_of_range",
                f"{zone.name!r} has {len(items)} item(s) in its queue; position {position} is past the end",
                hint=f"run `roonctl queue --zone {zone.name!r}` to see the queue",
                details={"position": position, "queue_size": len(items), "valid_ids": ids},
            )
        return ids[position - 1], _queue_item_title(items[position - 1])
    assert queue_item_id is not None
    if queue_item_id not in ids:
        shown = ", ".join(str(value) for value in ids[:12]) + (" ..." if len(ids) > 12 else "")
        raise NotFoundError(
            "queue_item_not_found",
            f"{zone.name!r} has no queue item {queue_item_id}",
            hint=(
                f"run `roonctl queue --zone {zone.name!r}` for the queue_item_id values "
                f"(valid: {shown or 'none'}); a queue position is not an id"
            ),
            details={"queue_item_id": queue_item_id, "queue_size": len(items), "valid_ids": ids},
        )
    return queue_item_id, _queue_item_title(items[ids.index(queue_item_id)])


@click.command(name="play-from-here")
@click.argument("queue_item_id", type=int, required=False)
@click.option(
    "--position",
    type=click.IntRange(1),
    default=None,
    help="1-based position in the zone's current queue; resolved to its queue_item_id.",
)
@click.pass_obj
def play_from_here(state: State, queue_item_id: int | None, position: int | None) -> None:
    """Jump the queue to a queue item and play from there; pass an id or --position.

    Roon does not acknowledge `play_from_here`; the command verifies the now-playing
    item itself and refuses to report a jump the zone never made.
    """
    if queue_item_id is None and position is None:
        raise UsageError(
            "pass a queue_item_id or --position N",
            hint="`roonctl queue` lists the queue_item_id values; --position is 1-based",
        )
    if queue_item_id is not None and position is not None:
        raise UsageError(
            "pass a queue_item_id or --position N, not both",
            hint="the id names one row outright; --position counts from the top of the queue",
        )
    client, zone, _outputs = _connected(state)
    resolved, title = _play_from_here_target(client, zone, queue_item_id, position)
    target: dict[str, object] = {"queue_item_id": resolved}
    if position is not None:
        target["position"] = position
    payload = action_payload("play-from-here", state, zone, **target)
    if _maybe_emit_dry(state, payload):
        return
    client.transport.play_from_here(zone.zone_id, resolved)
    if title:
        wait_for_effect(
            client,
            zone,
            lambda current, _lines: play_shows(current, title=title, leaf=True),
            action="play-from-here",
            planned=[title],
        )
    else:
        # A queue item with no display lines has nothing to match; prove playback
        # started instead of reporting a jump the Core may have ignored.
        wait_for_effect(
            client,
            zone,
            lambda current, _lines: None if current.get("state") == "playing" else "the zone is not playing",
            action="play-from-here",
            planned=[f"queue item {resolved}"],
        )
    emit(state, payload)


@click.command(name="pause-all")
@click.pass_obj
def pause_all(state: State) -> None:
    """Pause every zone.

    The Core pauses every zone in one request, so the dry-run plan names the zones it
    covers; a --zone or profile zone cannot narrow it and is reported as ignored.
    """
    client = state.client()
    zones = client.zones()
    target: dict[str, object] = {
        "scope": "all",
        "zones": [
            {"zone_id": zone.get("zone_id"), "display_name": zone.get("display_name"), "state": zone.get("state")}
            for zone in zones
        ],
    }
    payload: dict[str, object] = {"command": "pause-all", "dry_run": state.dry_run, "target": target}
    if state.zone_query:
        payload["warnings"] = [f"pause-all pauses every zone; --zone {state.zone_query!r} does not narrow it"]
    if not _maybe_emit_dry(state, payload):
        client.transport.pause_all()
        emit(state, payload)


def _transport_command(name: str, control: str, help_text: str) -> None:
    @click.command(name=name)
    @click.pass_obj
    def command(state: State) -> None:
        client, zone, _outputs = _connected(state)
        payload = action_payload(name, state, zone, control=control)
        if _maybe_emit_dry(state, payload):
            return
        client.transport.control(zone.zone_id, control)
        emit(state, payload)

    command.__doc__ = help_text
    app.add_command(command)


_transport_command("pause", "pause", "Pause the zone.")
_transport_command("resume", "play", "Resume playback in the zone.")
_transport_command("playpause", "playpause", "Toggle play/pause.")
_transport_command("stop", "stop", "Stop the zone.")
_transport_command("next", "next", "Skip to the next track.")
_transport_command("previous", "previous", "Go back to the previous track.")

_output_command("standby", "standby")
_output_command("toggle-standby", "toggle_standby")
_output_command("convenience-switch", "convenience_switch")

for _command in (
    play,
    play_radio,
    action,
    seek,
    shuffle,
    loop,
    auto_radio,
    volume,
    mute,
    group,
    ungroup,
    transfer,
    play_from_here,
    pause_all,
):
    app.add_command(_command)
