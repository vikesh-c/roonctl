"""Shared click options and builders for item field filters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

import click

from ..errors import UsageError
from ..filters import FieldPattern, ItemFilter

F = TypeVar("F", bound=Callable[..., object])

MATCH_ANY_HELP = "Keep items whose any field contains TEXT (repeatable; AND across filters)."
MATCH_FIELD_HELP = "Keep items whose FIELD contains TEXT, e.g. subtitle=artist (repeatable)."
EXCLUDE_HELP = "Drop items whose any field contains TEXT (repeatable)."
EXCLUDE_FIELD_HELP = "Drop items whose FIELD contains TEXT, e.g. hint=action (repeatable)."


@dataclass(frozen=True)
class FilterOptions:
    """The nine filter option values, as one value a command can pass around."""

    match_any: tuple[str, ...] = ()
    match_title: tuple[str, ...] = ()
    match_subtitle: tuple[str, ...] = ()
    match_field: tuple[str, ...] = ()
    exclude_any: tuple[str, ...] = ()
    exclude_title: tuple[str, ...] = ()
    exclude_subtitle: tuple[str, ...] = ()
    exclude_field: tuple[str, ...] = ()
    regex: bool = False

    def build(self) -> ItemFilter:
        return build_item_filter(
            match_any=self.match_any,
            match_title=self.match_title,
            match_subtitle=self.match_subtitle,
            match_field=self.match_field,
            exclude_any=self.exclude_any,
            exclude_title=self.exclude_title,
            exclude_subtitle=self.exclude_subtitle,
            exclude_field=self.exclude_field,
            regex=self.regex,
        )


def _options() -> list[Callable[[F], F]]:
    return [
        click.option("--match", "match_any", multiple=True, metavar="TEXT", help=MATCH_ANY_HELP),
        click.option("--match-title", "match_title", multiple=True, metavar="TEXT", help="Match the title field."),
        click.option(
            "--match-subtitle",
            "match_subtitle",
            multiple=True,
            metavar="TEXT",
            help="Match the subtitle (artist) field.",
        ),
        click.option("--match-field", "match_field", multiple=True, metavar="FIELD=TEXT", help=MATCH_FIELD_HELP),
        click.option("--exclude", "exclude_any", multiple=True, metavar="TEXT", help=EXCLUDE_HELP),
        click.option("--exclude-title", "exclude_title", multiple=True, metavar="TEXT", help="Exclude by title."),
        click.option(
            "--exclude-subtitle",
            "exclude_subtitle",
            multiple=True,
            metavar="TEXT",
            help="Exclude by subtitle (artist).",
        ),
        click.option("--exclude-field", "exclude_field", multiple=True, metavar="FIELD=TEXT", help=EXCLUDE_FIELD_HELP),
        click.option("--regex", is_flag=True, help="Treat every --match/--exclude value as a regular expression."),
    ]


def filter_options(fn: F) -> F:
    """Attach the filter option group to a command."""
    for option in reversed(_options()):
        fn = option(fn)
    return fn


def _field_pattern(value: str, regex: bool, option: str) -> FieldPattern:
    field, separator, text = value.partition("=")
    field = field.strip()
    if not separator or not field:
        raise UsageError(
            f"{option} wants FIELD=TEXT, got {value!r}",
            hint=f'{option} subtitle="test band"',
            code="invalid_filter",
        )
    return _pattern(field, text, regex)


def _pattern(field: str | None, text: str, regex: bool) -> FieldPattern:
    if not text:
        raise UsageError("a filter pattern cannot be empty", code="invalid_filter")
    return FieldPattern(text=text, field=field, regex=regex)


def build_item_filter(
    *,
    match_any: tuple[str, ...] = (),
    match_title: tuple[str, ...] = (),
    match_subtitle: tuple[str, ...] = (),
    match_field: tuple[str, ...] = (),
    exclude_any: tuple[str, ...] = (),
    exclude_title: tuple[str, ...] = (),
    exclude_subtitle: tuple[str, ...] = (),
    exclude_field: tuple[str, ...] = (),
    regex: bool = False,
) -> ItemFilter:
    includes = [
        *(_pattern(None, text, regex) for text in match_any),
        *(_pattern("title", text, regex) for text in match_title),
        *(_pattern("subtitle", text, regex) for text in match_subtitle),
        *(_field_pattern(value, regex, "--match-field") for value in match_field),
    ]
    excludes = [
        *(_pattern(None, text, regex) for text in exclude_any),
        *(_pattern("title", text, regex) for text in exclude_title),
        *(_pattern("subtitle", text, regex) for text in exclude_subtitle),
        *(_field_pattern(value, regex, "--exclude-field") for value in exclude_field),
    ]
    return ItemFilter(includes=tuple(includes), excludes=tuple(excludes))
