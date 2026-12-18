"""The machine contract: per-command metadata and the exit-code table.

``roonctl commands --json`` is generated from the live click tree plus this table, so
an agent can discover every command without scraping help text. A test asserts the
table and the click tree name exactly the same leaf commands.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .errors import ExitCode


@dataclass(frozen=True)
class CommandSpec:
    summary: str
    changes_state: bool = False
    dry_run: bool = False
    output: str = "object"
    examples: tuple[str, ...] = field(default_factory=tuple)


COMMANDS: dict[str, CommandSpec] = {
    # discovery and setup
    "discover": CommandSpec(
        "Find Roon Cores on every reachable network (multicast, broadcast, unicast sweep, Tailscale).",
        output="discover",
        examples=("roonctl discover", "roonctl discover --wait 3 --json"),
    ),
    "pair": CommandSpec(
        "Register this machine with a Core; waits for the Enable tap in Roon.",
        changes_state=True,
        dry_run=True,
        output="pair",
        examples=("roonctl pair --core main", "roonctl pair --host core.local --wait 120"),
    ),
    "status": CommandSpec(
        "Show Core reachability, authorization, zone count and token hygiene.",
        output="status",
        examples=("roonctl status", "roonctl status --json"),
    ),
    # read
    "zones": CommandSpec(
        "List zones, their state, volume and now-playing line.",
        output="zone_list",
        examples=("roonctl zones", "roonctl zones --zone Office"),
    ),
    "outputs": CommandSpec(
        "List outputs (the endpoints inside zones) with volume.",
        output="output_list",
        examples=("roonctl outputs", "roonctl outputs --zone Office"),
    ),
    "now": CommandSpec(
        "Show what a zone is playing, with seek position and settings.",
        output="now",
        examples=("roonctl now", "roonctl now --zone Office"),
    ),
    "queue": CommandSpec(
        "Read a zone's play queue (Roon's queue is read-only by API design).",
        output="queue",
        examples=("roonctl queue --zone Office", "roonctl queue --zone Office --limit 20"),
    ),
    "browse": CommandSpec(
        "Read any browse hierarchy, optionally descending a path of item titles.",
        output="browse",
        examples=(
            "roonctl browse",
            "roonctl browse Library Albums",
            'roonctl browse Library Albums "Test Album"',
            "roonctl browse --hierarchy playlists --all",
            'roonctl browse --hierarchy settings Search --input "query"',
        ),
    ),
    "search": CommandSpec(
        "Search the library and streaming services as the Core exposes them.",
        output="browse",
        examples=('roonctl search "test artist"', 'roonctl search "test album" --limit 10'),
    ),
    "albums": CommandSpec("List albums.", output="browse", examples=("roonctl albums --limit 20",)),
    "artists": CommandSpec("List artists.", output="browse", examples=("roonctl artists --limit 20",)),
    "tracks": CommandSpec("List tracks.", output="browse", examples=("roonctl tracks --limit 20",)),
    "genres": CommandSpec("List genres.", output="browse", examples=("roonctl genres",)),
    "composers": CommandSpec("List composers.", output="browse", examples=("roonctl composers",)),
    "playlists": CommandSpec("List playlists.", output="browse", examples=("roonctl playlists",)),
    "internet-radio": CommandSpec(
        "List internet radio stations.",
        output="browse",
        examples=("roonctl internet-radio",),
    ),
    # playback
    "play": CommandSpec(
        "Play an item by browse path, item_key or search query, choosing a play action.",
        changes_state=True,
        dry_run=True,
        output="play",
        examples=(
            'roonctl play --zone Office Library Albums "Test Album"',
            'roonctl play --zone Office --search "test album"',
            'roonctl play --zone Office --search "test album" --type album',
            'roonctl play --zone Office --item-key 1234 --action "Play Now"',
            'roonctl play --zone Office TIDAL "Your Favorites" Tracks "Test Track" --match-subtitle Test Singer',
            'roonctl play --zone Office TIDAL "Your Favorites" Tracks --match-title "Test Track" --index 1',
            'roonctl play --zone Office Library Albums "Test Album" --dry-run',
        ),
    ),
    "play-all": CommandSpec(
        "Play or queue every item in a browse list that matches the field filters.",
        changes_state=True,
        dry_run=True,
        output="play_all",
        examples=(
            'roonctl play-all --zone Office TIDAL "Your Favorites" Tracks --match "Test Band" --dry-run',
            'roonctl play-all --zone Office TIDAL "Your Favorites" Tracks --match-title "Test Song" --action Queue',
            'roonctl play-all --zone Office --hierarchy albums --match "Test Album" --limit 5 --dry-run',
        ),
    ),
    "play-radio": CommandSpec(
        "Start Roon Radio from an item.",
        changes_state=True,
        dry_run=True,
        output="play",
        examples=(
            'roonctl play-radio --zone Office --search "test artist"',
            "roonctl play-radio --zone Office --item-key 1234",
        ),
    ),
    "action": CommandSpec(
        "Run any named action on an item (queue, add next, start radio, ...).",
        changes_state=True,
        dry_run=True,
        output="play",
        examples=(
            'roonctl action --zone Office --search "test album" --action "Queue"',
            'roonctl action --zone Office --search "test album" --type track --action "Add Next"',
            'roonctl action --zone Office --item-key 1234 --action "Start Radio"',
            'roonctl action --zone Office TIDAL "Your Favorites" Tracks "Test Track" --match-subtitle Test Rapper',
        ),
    ),
    "seek": CommandSpec(
        "Seek within the current track, absolutely or relatively.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl seek --zone Office --to 90", "roonctl seek --zone Office --by -10"),
    ),
    "shuffle": CommandSpec(
        "Turn shuffle on, off, or toggle it.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl shuffle on --zone Office", "roonctl shuffle toggle --zone Office"),
    ),
    "loop": CommandSpec(
        "Show or set the loop mode (disabled, loop, loop_one, next).",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl loop --zone Office", "roonctl loop loop_one --zone Office"),
    ),
    "auto-radio": CommandSpec(
        "Turn Roon Radio's automatic continuation on, off, or toggle it.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl auto-radio on --zone Office",),
    ),
    "volume": CommandSpec(
        "Read or change volume: absolute percent, relative percent, native steps or raw units.",
        changes_state=True,
        dry_run=True,
        output="volume",
        examples=(
            "roonctl volume --zone Office",
            "roonctl volume --zone Office --set 40",
            "roonctl volume --zone Office --by -5",
            "roonctl volume --zone Office --step +1",
        ),
    ),
    "mute": CommandSpec(
        "Mute, unmute, or toggle mute; --all covers every mutable zone.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl mute on --zone Office", "roonctl mute toggle --zone Office", "roonctl mute on --all"),
    ),
    "standby": CommandSpec(
        "Put an output into standby.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl standby --zone Office",),
    ),
    "toggle-standby": CommandSpec(
        "Toggle an output's standby state.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl toggle-standby --zone Office",),
    ),
    "convenience-switch": CommandSpec(
        "Convenience-switch an output out of standby.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl convenience-switch --zone Office",),
    ),
    "group": CommandSpec(
        "Group two or more outputs (the first output's queue is kept).",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl group Office Desk",),
    ),
    "ungroup": CommandSpec(
        "Ungroup outputs that are currently grouped.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl ungroup Office Desk",),
    ),
    "transfer": CommandSpec(
        "Transfer a zone's queue and playback to another zone.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl transfer --from Office --to Living-Room",),
    ),
    "play-from-here": CommandSpec(
        "Jump the queue to a queue_item_id or 1-based --position; the item is validated first.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=(
            "roonctl play-from-here 12 --zone Office",
            "roonctl play-from-here --position 3 --zone Office",
        ),
    ),
    "pause": CommandSpec(
        "Pause the zone.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl pause --zone Office",),
    ),
    "resume": CommandSpec(
        "Resume playback in a paused zone (transport control play).",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl resume --zone Office",),
    ),
    "playpause": CommandSpec(
        "Toggle play/pause.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl playpause --zone Office",),
    ),
    "stop": CommandSpec(
        "Stop the zone.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl stop --zone Office",),
    ),
    "next": CommandSpec(
        "Skip to the next track.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl next --zone Office",),
    ),
    "previous": CommandSpec(
        "Go back to the previous track.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl previous --zone Office",),
    ),
    "pause-all": CommandSpec(
        "Pause every zone.",
        changes_state=True,
        dry_run=True,
        output="action_result",
        examples=("roonctl pause-all",),
    ),
    # media
    "art": CommandSpec(
        "Fetch the current album art for a zone.",
        output="image",
        examples=(
            "roonctl art --zone Office --out cover.jpg",
            "roonctl art --zone Office --out cover.jpg --original",
        ),
    ),
    "image": CommandSpec(
        "Fetch any image_key as JPEG or PNG, resized or at original size.",
        output="image",
        examples=(
            "roonctl image --key abc123 --out art.png --format image/png",
            "roonctl image --key abc123 --out art.jpg --original",
        ),
    ),
    # live
    "watch": CommandSpec(
        "Stream zone, seek, queue and output events as NDJSON until stopped.",
        output="watch_event",
        examples=(
            "roonctl watch --zone Office",
            "roonctl watch --queue --max-events 5 --json",
            "roonctl watch --outputs --duration 30 --json",
        ),
    ),
    # library reads
    "stats": CommandSpec(
        "Library counts, top artists by tracks and albums, and genre breakdown, read through the browse API.",
        output="library_stats",
        examples=("roonctl stats", "roonctl stats --top 5 --compact"),
    ),
    "radio-now": CommandSpec(
        "Start Roon Radio from the track the zone is playing now, found exactly in the library (replaces the queue).",
        changes_state=True,
        dry_run=True,
        output="radio_now",
        examples=("roonctl radio-now --zone Office --dry-run", "roonctl radio-now --zone Office"),
    ),
    # introspection and setup
    "config": CommandSpec("Show or edit multi-Core and profile configuration.", output="config"),
    "config show": CommandSpec("Show the effective configuration (never tokens).", output="config"),
    "config path": CommandSpec("Print the config and token file paths.", output="config"),
    "config init": CommandSpec(
        "Create an empty config file, refusing to overwrite one.",
        changes_state=True,
        dry_run=True,
        output="config",
    ),
    "config core list": CommandSpec("List configured Cores.", output="config"),
    "config core add": CommandSpec(
        "Add or update a named Core.",
        changes_state=True,
        dry_run=True,
        output="config",
        examples=("roonctl config core add main --host 192.0.2.10 --port 9330",),
    ),
    "config core remove": CommandSpec("Remove a named Core.", changes_state=True, dry_run=True, output="config"),
    "config core use": CommandSpec("Make a Core the default.", changes_state=True, dry_run=True, output="config"),
    "config profile list": CommandSpec("List named profiles.", output="config"),
    "config profile add": CommandSpec(
        "Add or update a profile (a named set of defaults).",
        changes_state=True,
        dry_run=True,
        output="config",
        examples=("roonctl config profile add office --core main --zone Office",),
    ),
    "config profile remove": CommandSpec("Remove a profile.", changes_state=True, dry_run=True, output="config"),
    "config profile use": CommandSpec("Make a profile the default.", changes_state=True, dry_run=True, output="config"),
    "commands": CommandSpec(
        "Machine-readable command tree, exit codes and output schema names.",
        output="commands",
        examples=("roonctl commands --json",),
    ),
    "schema": CommandSpec(
        "Print the JSON Schema for a command's output.",
        output="schema",
        examples=("roonctl schema zone_list", "roonctl schema --command zones"),
    ),
    "skill": CommandSpec("Show or install the portable agent skill.", output="skill"),
    "skill show": CommandSpec(
        "Print the agent skill (SKILL.md), or the full reference with --reference.", output="skill"
    ),
    "skill path": CommandSpec("Print the bundled skill path.", output="skill"),
    "skill targets": CommandSpec(
        "Show every supported agent, where the skill goes and whether it is current.", output="skill"
    ),
    "skill install": CommandSpec(
        "Install the skill for one or more agents; --target NAME|all|detected|PATH.",
        changes_state=True,
        dry_run=True,
        output="skill",
        examples=(
            "roonctl skill install --target hermes",
            "roonctl skill install --target all",
            "roonctl skill install --target detected --dry-run",
        ),
    ),
}

EXIT_CODES: tuple[dict[str, object], ...] = (
    {"code": int(ExitCode.OK), "name": "ok", "meaning": "the command succeeded"},
    {"code": int(ExitCode.ERROR), "name": "error", "meaning": "an unexpected failure"},
    {"code": int(ExitCode.USAGE), "name": "usage", "meaning": "bad arguments or configuration"},
    {"code": int(ExitCode.CONNECT), "name": "connect", "meaning": "the Core could not be reached"},
    {"code": int(ExitCode.AUTH), "name": "auth", "meaning": "pairing is required or was refused"},
    {"code": int(ExitCode.NOT_FOUND), "name": "not_found", "meaning": "a zone, output, item or Core does not exist"},
    {"code": int(ExitCode.AMBIGUOUS), "name": "ambiguous", "meaning": "more than one object matched; disambiguate"},
    {"code": int(ExitCode.UNSUPPORTED), "name": "unsupported", "meaning": "the Core or endpoint cannot do this"},
    {"code": int(ExitCode.TIMEOUT), "name": "timeout", "meaning": "the Core did not reply in time"},
    {"code": int(ExitCode.REFUSED), "name": "refused", "meaning": "the Core understood but declined the request"},
    {"code": int(ExitCode.PROTOCOL), "name": "protocol", "meaning": "the Core sent an unexpected message"},
)
