"""Field filters over browse items.

Roon's browse API returns list items as JSON objects. The documented fields are
``title``, ``subtitle``, ``image_key``, ``item_key``, ``hint`` and ``input_prompt``
(itself an object), and the Core may add fields later. A filter therefore flattens
*every* value an item carries into dotted field paths and matches against those, so a
new Roon field is filterable the day it appears without a code change.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field

from .errors import NotFoundError, UsageError
from .models import BrowseItem
from .resolve import fold_name, match_one


def _flatten(value: object, prefix: str, fields: dict[str, list[str]]) -> None:
    if isinstance(value, str):
        fields.setdefault(prefix, []).append(value)
    elif isinstance(value, bool):
        fields.setdefault(prefix, []).append("true" if value else "false")
    elif isinstance(value, (int, float)):
        fields.setdefault(prefix, []).append(str(value))
    elif isinstance(value, Mapping):
        for key, child in value.items():
            _flatten(child, f"{prefix}.{key}" if prefix else str(key), fields)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _flatten(child, f"{prefix}.{index}", fields)


def item_fields(item: Mapping[str, object]) -> dict[str, list[str]]:
    """Every scalar value in a browse item, keyed by its dotted field path."""
    fields: dict[str, list[str]] = {}
    _flatten(dict(item), "", fields)
    return fields


def field_names(items: Sequence[BrowseItem]) -> list[str]:
    """Sorted field paths present across a list, for error details and --dry-run."""
    names: set[str] = set()
    for item in items:
        names.update(item_fields(item))
    return sorted(names)


@dataclass(frozen=True)
class FieldPattern:
    """One substring or regex test against one field (or every field when None)."""

    text: str
    field: str | None = None
    regex: bool = False
    _compiled: re.Pattern[str] | None = dataclass_field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.regex:
            try:
                compiled = re.compile(self.text, re.IGNORECASE)
            except re.error as exc:
                raise UsageError(
                    f"invalid regular expression {self.text!r}: {exc}",
                    code="invalid_regex",
                    hint="quote the pattern, and remember --regex applies to every --match/--exclude value",
                ) from exc
            object.__setattr__(self, "_compiled", compiled)

    def _values(self, item: Mapping[str, object]) -> list[str]:
        fields = item_fields(item)
        if self.field is None:
            return [value for values in fields.values() for value in values]
        wanted = self.field.casefold()
        return [value for name, values in fields.items() if name.casefold() == wanted for value in values]

    def _pattern(self) -> re.Pattern[str]:
        pattern = self._compiled
        if pattern is None:  # __post_init__ compiles when regex is set
            pattern = re.compile(self.text, re.IGNORECASE)
            object.__setattr__(self, "_compiled", pattern)
        return pattern

    def matches(self, item: Mapping[str, object]) -> bool:
        values = self._values(item)
        if self.regex:
            return any(self._pattern().search(fold_name(value)) for value in values)
        needle = fold_name(self.text)
        return any(needle in fold_name(value) for value in values)

    def to_dict(self) -> dict[str, object]:
        return {"field": self.field, "text": self.text, "regex": self.regex}


def _filter_label(pattern: FieldPattern, *, exclude: bool) -> str:
    """The command-line option that produced one pattern, for a warning."""
    option = "--exclude" if exclude else "--match"
    field = (pattern.field or "").casefold()
    if field in {"title", "subtitle"}:
        option = f"{option}-{field}"
    elif field:
        option = f"{option}-field"
        return f"{option} {pattern.field}={pattern.text!r}"
    return f"{option} {pattern.text!r}"


@dataclass(frozen=True)
class ItemFilter:
    """AND over includes, then drop anything an exclude matches."""

    includes: tuple[FieldPattern, ...] = ()
    excludes: tuple[FieldPattern, ...] = ()

    @property
    def active(self) -> bool:
        return bool(self.includes or self.excludes)

    def matches(self, item: Mapping[str, object]) -> bool:
        if not all(pattern.matches(item) for pattern in self.includes):
            return False
        return not any(pattern.matches(item) for pattern in self.excludes)

    def filter(self, items: Sequence[BrowseItem]) -> list[BrowseItem]:
        return [item for item in items if self.matches(item)]

    def warnings(self, items: Sequence[BrowseItem]) -> list[str]:
        """One warning per filter that matched no item in this list.

        A filter that matches nothing is indistinguishable from a filter that was
        never written: a mistyped ``--exclude`` silently keeps the row it was meant
        to drop. Naming the option is enough for the caller to see the typo.
        """
        return [
            f"{_filter_label(pattern, exclude=exclude)} matched no item"
            for exclude, patterns in ((False, self.includes), (True, self.excludes))
            for pattern in patterns
            if not any(pattern.matches(item) for item in items)
        ]

    def to_dict(self) -> dict[str, object]:
        return {
            "match": [pattern.to_dict() for pattern in self.includes],
            "exclude": [pattern.to_dict() for pattern in self.excludes],
        }


@dataclass(frozen=True)
class ItemSelector:
    """Pick one item from the final browse level.

    ``index`` is a zero-based position in the filtered level. It is stable for the
    lifetime of one command because Roon keeps the browse level fixed on its side
    while the connection is open, and it gives agents a way to choose between two
    same-titled rows without relying on session-scoped item keys.
    """

    item_filter: ItemFilter = ItemFilter()
    index: int | None = None

    def select(
        self,
        items: Sequence[BrowseItem],
        *,
        name: str | None,
        kind: str,
        describe: Callable[[BrowseItem], Mapping[str, object]],
        hint: str | None,
        context: Mapping[str, object] | None = None,
        warnings: list[str] | None = None,
    ) -> BrowseItem:
        if warnings is not None:
            warnings.extend(self.item_filter.warnings(items))
        candidates = self.item_filter.filter(items)
        if self.item_filter.active and not candidates:
            raise NotFoundError(
                "no_items_matched",
                "no item matches the field filters",
                hint="run the same command without the filters, or check `--match-field` names",
                details={
                    "filters": self.item_filter.to_dict(),
                    "available_fields": field_names(items),
                    **(context or {}),
                },
            )
        if self.index is not None:
            if self.index >= len(candidates):
                raise NotFoundError(
                    "index_out_of_range",
                    f"there are only {len(candidates)} candidate items, so --index {self.index} is out of range",
                    hint="pass a smaller --index (zero-based) or widen the filters",
                    details={"index": self.index, "candidates": len(candidates), **(context or {})},
                )
            return candidates[self.index]
        if name is None:
            raise UsageError("an item name or --index is required", hint="pass the item title or --index N")
        return match_one(
            name,
            candidates,
            key=lambda item: item.get("title", ""),
            kind=kind,
            describe=describe,
            hint=hint,
        )[0]
