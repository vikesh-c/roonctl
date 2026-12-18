"""JSON Schema fragments for every documented output shape.

These are deliberately permissive about fields Roon may add (``additionalProperties:
true``) and strict about the fields we promise. Agents can validate the parts they
depend on without breaking when the Core grows a field.
"""

from __future__ import annotations

_TITLE_LINES: dict[str, object] = {
    "type": "object",
    "properties": {
        "line1": {"type": "string"},
        "line2": {"type": "string"},
        "line3": {"type": "string"},
    },
    "additionalProperties": True,
}

NOW_PLAYING: dict[str, object] = {
    "type": "object",
    "properties": {
        # Roon sends explicit nulls on a stopped zone (seek_position, length,
        # image_key), and a stream can have no length at all.
        "seek_position": {"type": ["integer", "null"]},
        "length": {"type": ["integer", "null"]},
        "image_key": {"type": ["string", "null"]},
        "one_line": _TITLE_LINES,
        "two_line": _TITLE_LINES,
        "three_line": _TITLE_LINES,
    },
    "additionalProperties": True,
}

QUEUE_ITEM: dict[str, object] = {
    "type": "object",
    "required": ["queue_item_id"],
    "properties": {
        "queue_item_id": {"type": "integer"},
        "length": {"type": ["integer", "null"]},
        "image_key": {"type": ["string", "null"]},
        "one_line": _TITLE_LINES,
        "two_line": _TITLE_LINES,
        "three_line": _TITLE_LINES,
    },
    "additionalProperties": True,
}

RESOLVED_ZONE: dict[str, object] = {
    "type": "object",
    "required": ["zone_id", "display_name", "matched_by"],
    "properties": {
        "zone_id": {"type": "string"},
        "display_name": {"type": "string"},
        "matched_by": {"type": "string"},
    },
    "additionalProperties": True,
}

TOKENS_AUDIT: dict[str, object] = {
    "type": "object",
    "required": ["path", "exists", "secure"],
    "properties": {
        "path": {"type": "string"},
        "exists": {"type": "boolean"},
        "mode": {"type": ["string", "null"]},
        "secure": {"type": "boolean"},
        "repaired": {"type": "boolean"},
    },
    "additionalProperties": True,
}

VOLUME: dict[str, object] = {
    "type": ["object", "null"],
    "properties": {
        "type": {"type": "string", "enum": ["number", "db", "incremental"]},
        "min": {"type": "number"},
        "max": {"type": "number"},
        "value": {"type": "number"},
        "step": {"type": "number"},
        "is_muted": {"type": "boolean"},
    },
    "additionalProperties": True,
}

OUTPUT: dict[str, object] = {
    "type": "object",
    "required": ["output_id", "display_name"],
    "properties": {
        "output_id": {"type": "string"},
        "zone_id": {"type": "string"},
        "display_name": {"type": "string"},
        "state": {"type": "string", "enum": ["playing", "paused", "loading", "stopped"]},
        "volume": VOLUME,
        "volume_percent": {"type": ["integer", "null"], "minimum": 0, "maximum": 100},
        "source_controls": {"type": "array", "items": {"type": "object"}},
    },
    "additionalProperties": True,
}

ZONE: dict[str, object] = {
    "type": "object",
    "required": ["zone_id", "display_name"],
    "properties": {
        "zone_id": {"type": "string"},
        "display_name": {"type": "string"},
        "state": {"type": "string", "enum": ["playing", "paused", "loading", "stopped"]},
        "outputs": {"type": "array", "items": OUTPUT},
        "seek_position": {"type": ["integer", "null"]},
        "queue_items_remaining": {"type": "integer"},
        "queue_time_remaining": {"type": "integer"},
        "settings": {
            "type": "object",
            "properties": {
                "loop": {"type": "string", "enum": ["loop", "loop_one", "disabled", "next"]},
                "shuffle": {"type": "boolean"},
                "auto_radio": {"type": "boolean"},
            },
            "additionalProperties": True,
        },
        "now_playing": NOW_PLAYING,
    },
    "additionalProperties": True,
}

ITEM: dict[str, object] = {
    "type": "object",
    "required": ["title"],
    "properties": {
        "title": {"type": "string"},
        "subtitle": {"type": ["string", "null"]},
        "image_key": {"type": ["string", "null"]},
        "item_key": {"type": "string"},
        "hint": {"type": ["string", "null"], "enum": ["action", "action_list", "list", "header", None]},
        "input_prompt": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "action": {"type": "string"},
                "value": {"type": ["string", "null"]},
                "is_password": {"type": "boolean"},
            },
            "additionalProperties": True,
        },
    },
    "additionalProperties": True,
}

VOLUME_VIEW: dict[str, object] = {
    "type": "object",
    "required": ["output_id", "display_name"],
    "properties": {
        "output_id": {"type": "string"},
        "display_name": {"type": "string"},
        "type": {"type": ["string", "null"]},
        "percent": {"type": ["integer", "null"]},
        "raw": {"type": ["number", "null"]},
        "min": {"type": ["number", "null"]},
        "max": {"type": ["number", "null"]},
        "step": {"type": ["number", "null"]},
        "muted": {"type": ["boolean", "null"]},
    },
    "additionalProperties": True,
}

ACTION_RESULT: dict[str, object] = {
    # Two shapes share this schema: a transport action (command/zone/target) and an
    # item action (item/action/executed/available_actions). Both carry ``dry_run``, so
    # that is the only field a caller can rely on in either.
    "type": "object",
    "required": ["dry_run"],
    "properties": {
        "command": {"type": "string"},
        "dry_run": {"type": "boolean"},
        "zone": {"type": "object"},
        "target": {"type": "object"},
        "item": {"type": "string"},
        "item_key": {"type": ["string", "null"]},
        "action": {"type": "string"},
        "executed": {"type": "boolean"},
        "available_actions": {"type": "array", "items": {"type": "string"}},
        "actions": {"type": "array", "items": {"type": "string"}},
        "search_path": {"type": "array", "items": {"type": "string"}},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": True,
}

WATCH_EVENT: dict[str, object] = {
    "type": "object",
    "required": ["event", "ts"],
    "properties": {
        "event": {
            "type": "string",
            "enum": [
                "snapshot",
                "zone",
                "seek",
                "zone_removed",
                "queue",
                "output",
                "output_removed",
                "heartbeat",
                "end",
            ],
        },
        "ts": {"type": "string", "format": "date-time"},
        "zone_id": {"type": ["string", "null"]},
        "change": {"type": "string"},
        "zone": {"type": "object"},
        "zones": {"type": "array", "items": ZONE},
        "queue_items": {"type": "array", "items": QUEUE_ITEM},
        "seek_position": {"type": ["integer", "null"]},
        "queue_time_remaining": {"type": "integer"},
        "items": {"type": "array", "items": QUEUE_ITEM},
        "output": OUTPUT,
        "output_id": {"type": "string"},
        "outputs": {"type": "array", "items": OUTPUT},
        "changes": {"type": "array", "items": {"type": "object"}},
        "events": {"type": "integer"},
        "reason": {
            "type": "string",
            "enum": ["signal", "duration", "max_events", "unsubscribed", "connection_lost"],
        },
    },
    "additionalProperties": True,
}

PLAY_ALL: dict[str, object] = {
    "type": "object",
    "required": ["command", "zone", "source", "matched", "selected", "action", "items", "dry_run", "executed"],
    "properties": {
        "command": {"type": "string", "enum": ["play-all"]},
        "dry_run": {"type": "boolean"},
        "executed": {"type": "boolean"},
        "zone": ZONE,
        "source": {
            "type": "object",
            "properties": {
                "hierarchy": {"type": "string"},
                "path": {"type": "array", "items": {"type": "string"}},
                "search": {"type": ["string", "null"]},
                "type": {"type": ["string", "null"]},
                "title": {"type": ["string", "null"]},
                "count": {"type": ["integer", "null"]},
                "loaded": {"type": "integer"},
            },
            "additionalProperties": True,
        },
        "filters": {"type": "object"},
        "action": {"type": "string", "enum": ["play-now-then-queue", "queue", "add-next"]},
        "shuffle": {"type": "boolean"},
        "limit": {"type": ["integer", "null"]},
        "matched": {"type": "integer", "minimum": 0},
        "selected": {"type": "integer", "minimum": 0},
        "playable": {"type": "integer", "minimum": 0},
        "complete": {"type": "boolean"},
        "state_after": {"type": ["string", "null"]},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["position", "title", "playable"],
                "properties": {
                    "position": {"type": "integer"},
                    "title": {"type": "string"},
                    "subtitle": {"type": ["string", "null"]},
                    "item_key": {"type": ["string", "null"]},
                    "hint": {"type": ["string", "null"]},
                    "action": {"type": ["string", "null"]},
                    "playable": {"type": "boolean"},
                    "reason": {"type": "string"},
                    "available_actions": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": True,
            },
        },
        "skipped": {"type": "array", "items": {"type": "object"}},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": True,
}

_LIBRARY_ROW: dict[str, object] = {
    "type": "object",
    "properties": {
        "title": {"type": ["string", "null"]},
        "subtitle": {"type": ["string", "null"]},
        "copies": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": True,
}

LIBRARY_STATS: dict[str, object] = {
    "type": "object",
    "required": ["counts", "top_artists_by_tracks", "top_artists_by_albums", "genres", "top", "unavailable"],
    "properties": {
        "counts": {
            "type": "object",
            "required": ["tracks", "albums", "artists", "composers", "genres", "playlists"],
            "properties": {
                name: {"type": "integer", "minimum": 0}
                for name in ("tracks", "albums", "artists", "composers", "genres", "playlists")
            },
            "additionalProperties": False,
        },
        "top_artists_by_tracks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["artist", "tracks"],
                "properties": {"artist": {"type": "string"}, "tracks": {"type": "integer"}},
                "additionalProperties": True,
            },
        },
        "top_artists_by_albums": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["artist", "albums"],
                "properties": {"artist": {"type": "string"}, "albums": {"type": "integer"}},
                "additionalProperties": True,
            },
        },
        "genres": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "artists", "albums"],
                "properties": {
                    "name": {"type": "string"},
                    "artists": {"type": ["integer", "null"]},
                    "albums": {"type": ["integer", "null"]},
                },
                "additionalProperties": True,
            },
        },
        "top": {"type": "integer", "minimum": 1},
        "unavailable": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": True,
}

RADIO_NOW: dict[str, object] = {
    "type": "object",
    "required": ["zone", "seed", "resolved_by", "replaces_queue", "item", "action", "executed", "dry_run"],
    "properties": {
        "zone": {"type": "object"},
        "seed": {
            "type": "object",
            "required": ["title", "artist", "library"],
            "properties": {
                "title": {"type": "string"},
                "artist": {"type": ["string", "null"]},
                "library": _LIBRARY_ROW,
            },
            "additionalProperties": True,
        },
        "resolved_by": {"type": "string", "enum": ["library"]},
        "copies": {"type": "integer", "minimum": 1},
        "replaces_queue": {"type": "boolean"},
        "item": {"type": "string"},
        "item_key": {"type": ["string", "null"]},
        "action": {"type": "string"},
        "executed": {"type": "boolean"},
        "dry_run": {"type": "boolean"},
        "available_actions": {"type": "array", "items": {"type": "string"}},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": True,
}

ERROR: dict[str, object] = {
    "type": "object",
    "required": ["code", "message", "exit_code"],
    "properties": {
        "code": {"type": "string"},
        "message": {"type": "string"},
        "exit_code": {"type": "integer"},
        "hint": {"type": "string"},
        "details": {"type": "object"},
    },
    "additionalProperties": True,
}

SCHEMAS: dict[str, dict[str, object]] = {
    "object": {"type": "object", "additionalProperties": True},
    "error": ERROR,
    "zone": ZONE,
    "zone_list": {"type": "array", "items": ZONE},
    "output": OUTPUT,
    "output_list": {"type": "array", "items": OUTPUT},
    "now": {
        "type": "object",
        "required": ["zone_id", "display_name", "state"],
        "properties": {
            "zone_id": {"type": "string"},
            "display_name": {"type": "string"},
            "state": {"type": "string"},
            "now_playing": NOW_PLAYING,
            "settings": {"type": "object"},
            "outputs": {"type": "array", "items": OUTPUT},
        },
        "additionalProperties": True,
    },
    "browse": {
        "type": "object",
        "required": ["hierarchy", "items"],
        "properties": {
            "hierarchy": {"type": "string"},
            "title": {"type": ["string", "null"]},
            "count": {"type": ["integer", "null"]},
            "level": {"type": ["integer", "null"]},
            "offset": {"type": "integer"},
            "match": {"type": ["string", "null"]},
            "query": {"type": ["string", "null"]},
            "input": {"type": ["string", "null"]},
            "action": {"type": ["string", "null"]},
            "item_key": {"type": ["string", "null"]},
            "item_hint": {"type": ["string", "null"]},
            "executed": {"type": ["boolean", "null"]},
            "dry_run": {"type": ["boolean", "null"]},
            "message": {"type": ["string", "null"]},
            "is_error": {"type": ["boolean", "null"]},
            "items": {"type": "array", "items": ITEM},
            "warnings": {"type": "array", "items": {"type": "string"}},
        },
        "additionalProperties": True,
    },
    "queue": {
        "type": "object",
        "required": ["zone", "items"],
        "properties": {
            "zone": RESOLVED_ZONE,
            "items": {"type": "array", "items": QUEUE_ITEM},
        },
        "additionalProperties": True,
    },
    "play": {
        "type": "object",
        "required": ["item", "action", "executed", "dry_run"],
        "properties": {
            "item": {"type": "string"},
            "item_key": {"type": ["string", "null"]},
            "action": {"type": "string"},
            "executed": {"type": "boolean"},
            "dry_run": {"type": "boolean"},
            "available_actions": {"type": "array", "items": {"type": "string"}},
            "search_path": {"type": "array", "items": {"type": "string"}},
            "warnings": {"type": "array", "items": {"type": "string"}},
        },
        "additionalProperties": True,
    },
    "play_all": PLAY_ALL,
    "library_stats": LIBRARY_STATS,
    "radio_now": RADIO_NOW,
    "volume": {
        "type": "object",
        "required": ["zone", "outputs", "dry_run"],
        "properties": {
            "zone": {"type": "object"},
            "dry_run": {"type": "boolean"},
            "outputs": {"type": "array", "items": VOLUME_VIEW},
        },
        "additionalProperties": True,
    },
    "action_result": ACTION_RESULT,
    "image": {
        "type": "object",
        "required": ["image_key", "bytes"],
        "properties": {
            "image_key": {"type": "string"},
            "path": {"type": ["string", "null"]},
            "bytes": {"type": "integer"},
            "content_type": {"type": "string"},
            "requested_content_type": {"type": "string"},
            "warnings": {"type": "array", "items": {"type": "string"}},
        },
        "additionalProperties": True,
    },
    "watch_event": WATCH_EVENT,
    "discover": {
        "type": "object",
        "required": ["cores", "count"],
        "properties": {
            "cores": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["host", "port", "display_name"],
                    "properties": {
                        "host": {"type": "string"},
                        "port": {"type": "integer"},
                        "display_name": {"type": "string"},
                        "display_version": {"type": "string"},
                        "unique_id": {"type": "string"},
                    },
                    "additionalProperties": True,
                },
            },
            "count": {"type": "integer"},
        },
        "additionalProperties": True,
    },
    "pair": {
        "type": "object",
        "properties": {
            "event": {"type": "string", "enum": ["waiting", "paired", "already_paired", "would_pair"]},
            "paired": {"type": "boolean"},
            "core": {"type": "object"},
            "extension": {"type": "string"},
            "message": {"type": "string"},
            "token_path": {"type": "string"},
        },
        "additionalProperties": True,
    },
    "status": {
        "type": "object",
        "required": ["core", "authorized", "auto_discovered"],
        "properties": {
            "core": {
                "type": "object",
                "required": ["core_id", "host", "port"],
                "properties": {
                    "core_id": {"type": "string"},
                    "unique_id": {"type": ["string", "null"]},
                    "display_name": {"type": ["string", "null"]},
                    "display_version": {"type": ["string", "null"]},
                    "host": {"type": "string"},
                    "port": {"type": "integer"},
                },
                "additionalProperties": True,
            },
            "authorized": {"type": "boolean"},
            "auto_discovered": {"type": "boolean"},
            "zones": {"type": ["integer", "null"]},
            "outputs": {"type": ["integer", "null"]},
            "latency_ms": {"type": ["integer", "null"]},
            "error": {"type": ["string", "null"]},
            "config": {"type": "string"},
            "tokens": TOKENS_AUDIT,
            "client_version": {"type": "string"},
            "discovery": {
                "type": "object",
                "properties": {
                    "hosts_scanned": {"type": "integer"},
                    "duration_ms": {"type": "integer"},
                    "interfaces": {"type": "array", "items": {"type": "string"}},
                    "tailscale_peers": {"type": "integer"},
                },
                "additionalProperties": True,
            },
        },
        "additionalProperties": True,
    },
    "config": {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "tokens_path": {"type": "string"},
            "default_core": {"type": ["string", "null"]},
            "default_profile": {"type": ["string", "null"]},
            "timeout": {"type": "number"},
            "cores": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name", "host", "port"],
                    "properties": {
                        "name": {"type": "string"},
                        "host": {"type": "string"},
                        "port": {"type": "integer"},
                        "unique_id": {"type": "string"},
                    },
                    "additionalProperties": True,
                },
            },
            "profiles": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name", "volume_step"],
                    "properties": {
                        "name": {"type": "string"},
                        "volume_step": {"type": "integer"},
                        "core": {"type": "string"},
                        "zone": {"type": "string"},
                        "output": {"type": "string"},
                    },
                    "additionalProperties": True,
                },
            },
            "tokens": TOKENS_AUDIT,
        },
        "additionalProperties": True,
    },
    "commands": {
        "type": "object",
        "required": ["commands", "exit_codes"],
        "properties": {
            "commands": {"type": "array", "items": {"type": "object"}},
            "exit_codes": {"type": "array", "items": {"type": "object"}},
        },
        "additionalProperties": True,
    },
    "schema": {
        "type": "object",
        "required": ["name", "schema"],
        "properties": {"name": {"type": "string"}, "schema": {"type": "object"}},
        "additionalProperties": True,
    },
    "skill": {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "reference_path": {"type": ["string", "null"]},
            "version": {"type": "string"},
            "target": {"type": "string"},
            "status": {"type": "string"},
            "targets": {"type": "array", "items": {"type": "object"}},
            "content": {"type": "string"},
        },
        "additionalProperties": True,
    },
}
