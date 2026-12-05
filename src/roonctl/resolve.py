"""Turn a human name into exactly one Roon object, or fail with the candidates.

Agents retry and guess. A silent pick from two similar zone names is the worst
outcome, so every fuzzy stage requires exactly one match and otherwise raises
``AmbiguousError`` with the ids a caller needs to disambiguate.
"""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar

from .errors import AmbiguousError, NotFoundError, UsageError
from .models import Output, OutputRef, Zone, ZoneRef, display_name_of, parse_output
from .volume import volume_percent

T = TypeVar("T")

# Roon titles and zone names mix typographic characters: NBSP inside
# "We No Speak Americano", curly apostrophes, en/em dashes. A name typed by a
# human or an agent uses the plain equivalents, so fold them before matching.
_TYPOGRAPHIC = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
    }
)


def fold_name(text: str) -> str:
    """Casefold a name for matching after folding its typography to ASCII."""
    folded = unicodedata.normalize("NFKC", text).translate(_TYPOGRAPHIC)
    return " ".join(folded.split()).casefold()


@dataclass(frozen=True)
class Match:
    value: object
    matched_by: str


def _candidates(items: Sequence[T], describe: Callable[[T], Mapping[str, object]]) -> list[dict[str, object]]:
    return [dict(describe(item)) for item in items]


def match_one(
    query: str,
    items: Sequence[T],
    *,
    key: Callable[[T], str],
    kind: str,
    describe: Callable[[T], Mapping[str, object]],
    hint: str | None = None,
) -> tuple[T, str]:
    """Exact (case-insensitive), then unique prefix, then unique substring."""
    folded = fold_name(query)
    if not folded:
        raise UsageError(f"empty {kind} name")
    keyed = [(item, fold_name(key(item))) for item in items]
    exact = [item for item, value in keyed if value == folded]
    if len(exact) == 1:
        return exact[0], "exact"
    if len(exact) > 1:
        raise AmbiguousError(
            f"ambiguous_{kind}",
            f"{len(exact)} {kind}s are called {query!r}",
            query=query,
            candidates=_candidates(exact, describe),
            hint=hint or f"pass the exact {kind} id instead of the name",
        )
    for label, predicate in (
        ("prefix", lambda value: value.startswith(folded)),
        ("contains", lambda value: folded in value),
    ):
        close = [item for item, value in keyed if predicate(value)]
        if len(close) == 1:
            return close[0], label
        if len(close) > 1:
            raise AmbiguousError(
                f"ambiguous_{kind}",
                f"{len(close)} {kind}s match {query!r}",
                query=query,
                candidates=_candidates(close, describe),
                hint=hint or f"spell the full {kind} name, or pass an id",
            )
    raise NotFoundError(
        f"{kind}_not_found",
        f"no {kind} matches {query!r}",
        hint=hint or f"run `roonctl {kind}s` to list names",
        details={"query": query},
    )


def describe_zone(zone: Zone) -> ZoneRef:
    return {"zone_id": zone.get("zone_id"), "display_name": display_name_of(zone)}


def describe_output(output: Output) -> OutputRef:
    return {
        "output_id": output.get("output_id"),
        "display_name": output.get("display_name", ""),
        "zone_id": output.get("zone_id"),
    }


@dataclass(frozen=True)
class ResolvedZone:
    zone: Zone
    matched_by: str

    @property
    def zone_id(self) -> str:
        return self.zone.get("zone_id", "")

    @property
    def name(self) -> str:
        return display_name_of(self.zone)

    def to_dict(self) -> dict[str, object]:
        return {"zone_id": self.zone_id, "display_name": self.name, "matched_by": self.matched_by}


def _zone_output_pairs(zones: Sequence[Zone]) -> list[tuple[Zone, str]]:
    return [(zone, output.get("display_name", "")) for zone in zones for output in zone.get("outputs", [])]


def _unique(zones: Sequence[Zone]) -> list[Zone]:
    return list({zone.get("zone_id", ""): zone for zone in zones}.values())


def _ambiguous_zone(query: str, zones: Sequence[Zone], *, what: str) -> AmbiguousError:
    return AmbiguousError(
        "ambiguous_zone",
        f"more than one {what} matches {query!r}",
        query=query,
        candidates=_candidates(_unique(zones), describe_zone),
        hint="use the zone id from `roonctl zones`",
    )


def resolve_zone(zones: Sequence[Zone], query: str) -> ResolvedZone:
    """Accept a zone id, a zone name, or the name/id of an output inside a zone."""
    text = query.strip()
    if not text:
        raise UsageError("empty zone name")
    for zone in zones:
        if zone.get("zone_id") == text:
            return ResolvedZone(zone, "id")
    for zone in zones:
        for output in zone.get("outputs", []):
            if output.get("output_id") == text:
                return ResolvedZone(zone, "output_id")
    return _resolve_zone_by_name(zones, text)


def _resolve_zone_by_name(zones: Sequence[Zone], text: str) -> ResolvedZone:
    folded = fold_name(text)
    exact = [zone for zone in zones if fold_name(display_name_of(zone)) == folded]
    pairs = _zone_output_pairs(zones)
    exact_outputs = _unique([zone for zone, name in pairs if fold_name(name) == folded])
    if len(exact) == 1:
        return ResolvedZone(exact[0], "exact")
    if len(exact_outputs) == 1:
        return ResolvedZone(exact_outputs[0], "output_name")
    if len(exact) > 1 or len(exact_outputs) > 1:
        raise _ambiguous_zone(text, exact + exact_outputs, what="zone")
    try:
        zone, matched = match_one(
            text,
            list(zones),
            key=display_name_of,
            kind="zone",
            describe=describe_zone,
            hint="run `roonctl zones` for exact names",
        )
        return ResolvedZone(zone, matched)
    except NotFoundError:
        fuzzy = _unique([zone for zone, name in pairs if folded in fold_name(name)])
        if len(fuzzy) == 1:
            return ResolvedZone(fuzzy[0], "output_name")
        if len(fuzzy) > 1:
            raise _ambiguous_zone(text, fuzzy, what="output name") from None
        raise


def default_zone(zones: Sequence[Zone], query: str | None, profile_zone: str | None) -> ResolvedZone:
    """Flag, then ROONCTL_ZONE, then profile, then the only zone."""
    chosen = query or os.environ.get("ROONCTL_ZONE", "").strip() or profile_zone
    if chosen:
        return resolve_zone(zones, chosen)
    if len(zones) == 1:
        return ResolvedZone(zones[0], "only_zone")
    if not zones:
        raise NotFoundError("no_zones", "the Core reports no zones")
    names = ", ".join(display_name_of(zone) for zone in zones)
    raise UsageError(
        "no zone selected",
        hint=f"pass --zone NAME or set a default profile; zones: {names}",
        code="zone_required",
    )


def outputs_for_zone(zone: Zone, all_outputs: Sequence[Output]) -> list[Output]:
    """Merge zone summaries with the detailed output list (which carries volume)."""
    by_id = {output.get("output_id", ""): output for output in all_outputs}
    result: list[Output] = []
    for summary in zone.get("outputs", []):
        output_id = summary.get("output_id", "")
        detailed = by_id.get(output_id)
        merged: dict[str, object] = dict(summary)
        if detailed:
            merged.update(detailed)
        result.append(parse_output(merged))
    if not result:
        result = [output for output in all_outputs if output.get("zone_id") == zone.get("zone_id")]
    return result


def resolve_output(outputs: Sequence[Output], query: str, *, zone: Zone | None = None) -> tuple[Output, str]:
    candidates = list(outputs)
    if zone is not None:
        candidates = [output for output in candidates if output.get("zone_id") == zone.get("zone_id")]
    if not candidates:
        raise NotFoundError(
            "output_not_found",
            f"no output matches {query!r} in this zone",
            hint="run `roonctl outputs`",
        )
    return match_one(
        query,
        candidates,
        key=lambda output: output.get("display_name", ""),
        kind="output",
        describe=describe_output,
        hint="run `roonctl outputs` for exact names",
    )


def zone_volume_percent(zone: Zone, all_outputs: Sequence[Output]) -> int | None:
    for output in outputs_for_zone(zone, all_outputs):
        value = volume_percent(output)
        if value is not None:
            return value
    return None
