"""Human-readable views. JSON views are the raw objects; these are for people."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence

from .models import BrowseItem, Output, QueueItem, Zone, display_name_of
from .volume import volume_percent

# C0/C1 control characters (tab, newline and the rest of the printable range stay).
# A Core name, a track title or a file tag must not be able to retitle the window,
# clear the screen or set the clipboard when a human view is printed.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _encoding(stream: object) -> str:
    return getattr(stream, "encoding", None) or "utf-8"


def stream_text(text: str, stream: object | None = None) -> str:
    """Make ``text`` encodable on the target stream.

    Windows pipes and consoles default to the ANSI code page, so a Japanese album
    title or an em dash can raise ``UnicodeEncodeError`` on the way out. Human output
    replaces only the characters that stream cannot carry; JSON uses ``json_text``.
    """
    target = sys.stdout if stream is None else stream
    encoding = _encoding(target)
    try:
        text.encode(encoding)
    except LookupError:
        return text
    except UnicodeEncodeError:
        return text.encode(encoding, "replace").decode(encoding, "replace")
    return text


def terse_payload(payload: object) -> object:
    """Drop fields whose value is null, an empty string, list or object, recursively.

    Every value that is present is kept exactly as it was, including ``0`` and
    ``False``; lists keep their length and order, and list items are not removed.
    Actionable fields such as ``item_key``, ``zone_id``, ``three_line``, ``hint`` and
    ``error.code`` are never empty, so they always survive.
    """
    if isinstance(payload, dict):
        kept: dict[object, object] = {}
        for key, value in payload.items():
            reduced = terse_payload(value)
            if reduced is None or (isinstance(reduced, (str, list, dict)) and len(reduced) == 0):
                continue
            kept[key] = reduced
        return kept
    if isinstance(payload, (list, tuple)):
        return [terse_payload(item) for item in payload]
    return payload


def json_text(
    payload: object,
    *,
    indent: int | None = None,
    compact: bool = False,
    terse: bool = False,
    stream: object | None = None,
) -> str:
    """Serialise JSON the target stream can encode, escaping only when it must.

    ``ensure_ascii=False`` keeps readable non-ASCII JSON; a stream that cannot encode
    it gets the same document with ``\\uXXXX`` escapes, which is still valid JSON and
    loses nothing. ``compact`` drops the spaces after ``:`` and ``,`` for one-line JSON;
    ``terse`` removes null and empty fields first; the default stays byte-identical.
    """
    if terse:
        payload = terse_payload(payload)
    target = sys.stdout if stream is None else stream
    separators = (",", ":") if compact else None
    text = json.dumps(payload, indent=indent, ensure_ascii=False, default=str, separators=separators)
    try:
        text.encode(_encoding(target))
    except (LookupError, UnicodeEncodeError):
        return json.dumps(payload, indent=indent, ensure_ascii=True, default=str, separators=separators)
    return text


def safe(text: str) -> str:
    """Replace terminal control characters before text reaches stdout."""
    return _CONTROL.sub("\ufffd", text)


def fmt_time(seconds: float | int | None) -> str:
    if seconds is None:
        return "--:--"
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _seconds(value: object) -> float | int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, (int, float)) else None


def truncate(text: str, width: int) -> str:
    text = safe(text)
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], *, widths: Sequence[int] | None = None) -> str:
    materialised = [[safe(str(cell)) for cell in row] for row in rows]
    headers = [safe(str(header)) for header in headers]
    widths = (
        list(widths)
        if widths
        else [
            max(len(str(h)), *(len(str(r[i])) for r in materialised)) if materialised else len(str(h))
            for i, h in enumerate(headers)
        ]
    )
    lines = ["  ".join(str(h).ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    lines.extend("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in materialised)
    return "\n".join(lines)


def now_playing_line(zone: Zone) -> str:
    playing = zone.get("now_playing") or {}
    three = playing.get("three_line") or {}
    two = playing.get("two_line") or {}
    one = playing.get("one_line") or {}
    title = three.get("line1") or two.get("line1") or one.get("line1") or ""
    detail = three.get("line2") or two.get("line2") or ""
    if title and detail:
        return truncate(f"{title} — {detail}", 64)
    return truncate(title or detail or "—", 64)


def human_zones(zones: Sequence[Zone]) -> str:
    rows: list[list[str]] = []
    for zone in zones:
        percents = [value for output in zone.get("outputs", []) if (value := volume_percent(output)) is not None]
        volume = f"{percents[0]}%" if percents else "—"
        rows.append(
            [
                truncate(display_name_of(zone), 28),
                str(zone.get("state") or "unknown"),
                volume,
                now_playing_line(zone),
            ]
        )
    return table(["ZONE", "STATE", "VOLUME", "NOW PLAYING"], rows, widths=[28, 9, 7, 64])


def human_outputs(outputs: Sequence[Output]) -> str:
    rows: list[list[str]] = []
    for output in outputs:
        percent = volume_percent(output)
        rows.append(
            [
                truncate(output.get("display_name", ""), 28),
                truncate(str(output.get("zone_id") or ""), 22),
                str(output.get("state") or "unknown"),
                f"{percent}%" if percent is not None else "—",
            ]
        )
    return table(["OUTPUT", "ZONE ID", "STATE", "VOLUME"], rows, widths=[28, 22, 9, 7])


def human_now(zone: Zone) -> str:
    lines = [f"{display_name_of(zone)} — {zone.get('state') or 'unknown'}"]
    playing: Mapping[str, object] = zone.get("now_playing") or {}
    for key in ("three_line", "two_line", "one_line"):
        raw_text = playing.get(key)
        if isinstance(raw_text, Mapping) and raw_text:
            lines.extend(f"  {raw_text.get(field)}" for field in ("line1", "line2", "line3") if raw_text.get(field))
            break
    position = _seconds(playing.get("seek_position"))
    length = _seconds(playing.get("length"))
    extras: list[str] = []
    if position is not None and length is not None:
        extras.append(f"{fmt_time(position)} / {fmt_time(length)}")
    settings = zone.get("settings") or {}
    if settings:
        extras.append(f"shuffle {'on' if settings.get('shuffle') else 'off'}")
        extras.append(f"loop {settings.get('loop', 'disabled')}")
    if extras:
        lines.append("  " + "   ".join(extras))
    return "\n".join(lines)


def human_browse(items: Sequence[BrowseItem], title: str | None = None, offset: int = 0) -> str:
    if title:
        header = f"{title}"
        if items:
            header += f"  ({len(items)} shown)"
    else:
        header = f"{len(items)} item(s)"
    lines = [header]
    rows = [
        [
            str(offset + index),
            truncate(item.get("title", ""), 48),
            truncate(item.get("subtitle") or "", 28),
            item.get("hint") or "",
        ]
        for index, item in enumerate(items, start=1)
    ]
    lines.append(table(["#", "TITLE", "SUBTITLE", "HINT"], rows, widths=[4, 48, 28, 10]))
    return "\n".join(lines)


def human_queue(items: Sequence[QueueItem], zone_name: str) -> str:
    rows = []
    for item in items:
        three = item.get("three_line") or {}
        two = item.get("two_line") or {}
        one = item.get("one_line") or {}
        title = three.get("line1") or two.get("line1") or one.get("line1") or ""
        detail = three.get("line2") or two.get("line2") or ""
        rows.append(
            [
                str(item.get("queue_item_id", "")),
                truncate(str(title), 48),
                truncate(str(detail), 32),
                fmt_time(item.get("length")),
            ]
        )
    return f"Queue for {zone_name}\n" + table(["ID", "TITLE", "DETAIL", "LENGTH"], rows, widths=[8, 48, 32, 8])


def human_volume(views: Sequence[Mapping[str, object]]) -> str:
    rows = [
        [
            truncate(str(view.get("display_name") or ""), 28),
            f"{view['percent']}%" if view.get("percent") is not None else "—",
            "muted" if view.get("muted") else "",
            str(view.get("type") or ""),
        ]
        for view in views
    ]
    return table(["OUTPUT", "VOLUME", "MUTED", "TYPE"], rows, widths=[28, 7, 6, 12])


def human_play(outcome: Mapping[str, object]) -> str:
    verb = "would run" if outcome.get("dry_run") else "ran"
    return f"{verb} {outcome.get('action')!r} on {outcome.get('item')!r}"


def human_discover(data: Sequence[Mapping[str, object]] | Mapping[str, object]) -> str:
    if isinstance(data, Mapping):
        raw_cores = data.get("cores")
        meta: Mapping[str, object] = data
    else:
        raw_cores = data
        meta = {}
    cores = [core for core in raw_cores if isinstance(core, Mapping)] if isinstance(raw_cores, list) else []
    if not cores:
        return (
            "No Roon Cores answered on any interface, broadcast, unicast sweep or Tailscale peer.\n"
            "Pass --host HOST if the Core is on a network with no route from this machine."
        )
    rows = []
    for core in cores:
        sources = core.get("source")
        via = ", ".join(str(source) for source in sources) if isinstance(sources, list) else ""
        rows.append(
            [
                truncate(str(core.get("display_name") or ""), 28),
                str(core.get("host")),
                str(core.get("port")),
                truncate(str(core.get("display_version") or ""), 30),
                via,
            ]
        )
    rendered = table(["CORE", "HOST", "PORT", "VERSION", "VIA"], rows, widths=[28, 18, 6, 30, 18])
    if meta.get("duration_ms") is not None:
        interfaces = meta.get("interfaces")
        interface_count = len(interfaces) if isinstance(interfaces, list) else 0
        rendered += (
            f"\n{len(cores)} Core(s) in {meta['duration_ms']} ms; "
            f"{meta.get('hosts_scanned', 0)} hosts and {interface_count} interface(s) searched."
        )
    return rendered


def human_status(status: Mapping[str, object]) -> str:
    raw_core = status.get("core")
    core: Mapping[str, object] = raw_core if isinstance(raw_core, Mapping) else {}
    lines = [
        f"core:      {core.get('display_name', '?')} {core.get('display_version', '')}".rstrip(),
        f"address:   {core.get('host', '?')}:{core.get('port', '?')}",
        f"authorized:{' yes' if status.get('authorized') else ' no'}",
    ]
    if status.get("zones") is not None:
        lines.append(f"zones:     {status.get('zones')}")
    if status.get("latency_ms") is not None:
        lines.append(f"latency:   {status.get('latency_ms')} ms")
    raw_tokens = status.get("tokens")
    tokens: Mapping[str, object] = raw_tokens if isinstance(raw_tokens, Mapping) else {}
    if tokens:
        lines.append(f"token:     {'present' if tokens.get('exists') else 'missing'} ({tokens.get('path')})")
        if tokens.get("exists") and not tokens.get("secure"):
            lines.append("           permissions were repaired to 0600")
    if status.get("error"):
        lines.append(f"error:     {status['error']}")
    return "\n".join(lines)
