"""Field filters: flatten every browse field, match text or regex, combine with AND."""

from __future__ import annotations

import pytest

from roonctl.errors import AmbiguousError, NotFoundError, UsageError
from roonctl.filters import FieldPattern, ItemFilter, ItemSelector, field_names, item_fields
from roonctl.models import BrowseItem

ITEMS: list[BrowseItem] = [
    {
        "title": "Test Dupe",
        "subtitle": "Test Rapper",
        "item_key": "1:0",
        "image_key": "img-em",
        "hint": "action_list",
    },
    {
        "title": "Test Dupe",
        "subtitle": "Test Singer",
        "item_key": "1:1",
        "image_key": "img-ha",
        "hint": "action_list",
    },
    {"title": "Test Other", "subtitle": "Test Rapper", "item_key": "1:2", "hint": "action_list"},
    {"title": "Radio One", "subtitle": "Live", "item_key": "1:3", "hint": "action"},
]


def _filter(**kwargs) -> ItemFilter:
    return ItemFilter(**kwargs)


def test_flatten_exposes_dotted_paths_and_scalars() -> None:
    item = BrowseItem(title="Song", input_prompt={"prompt": "Search", "max_length": 40, "flags": [True, None]})
    fields = item_fields(item)
    assert fields["title"] == ["Song"]
    assert fields["input_prompt.prompt"] == ["Search"]
    assert fields["input_prompt.max_length"] == ["40"]
    assert fields["input_prompt.flags.0"] == ["true"]
    assert field_names([item]) == [
        "input_prompt.flags.0",
        "input_prompt.max_length",
        "input_prompt.prompt",
        "title",
    ]


def test_match_any_searches_title_and_subtitle() -> None:
    assert [item["title"] for item in _filter(includes=(FieldPattern("test rapper"),)).filter(ITEMS)] == [
        "Test Dupe",
        "Test Other",
    ]


def test_match_title_and_subtitle_narrow_a_duplicate_title() -> None:
    item_filter = _filter(
        includes=(FieldPattern("test dupe", field="title"), FieldPattern("test singer", field="subtitle"))
    )
    assert [item["item_key"] for item in item_filter.filter(ITEMS)] == ["1:1"]


def test_field_lookup_is_case_insensitive() -> None:
    assert [
        item["item_key"] for item in _filter(includes=(FieldPattern("img-ha", field="Image_Key"),)).filter(ITEMS)
    ] == ["1:1"]


def test_excludes_drop_matches_and_includes_are_anded() -> None:
    item_filter = _filter(
        includes=(FieldPattern("test dupe", field="title"),),
        excludes=(FieldPattern("test rapper"),),
    )
    assert [item["item_key"] for item in item_filter.filter(ITEMS)] == ["1:1"]


def test_regex_matches_with_case_insensitive_search() -> None:
    assert [item["title"] for item in _filter(includes=(FieldPattern(r"^test other", regex=True),)).filter(ITEMS)] == [
        "Test Other"
    ]


def test_invalid_regex_is_a_usage_error() -> None:
    with pytest.raises(UsageError) as excinfo:
        FieldPattern("[unclosed", regex=True)
    assert excinfo.value.code == "invalid_regex"


def test_to_dict_reports_the_pattern() -> None:
    assert _filter(includes=(FieldPattern("x", field="title", regex=True),)).to_dict() == {
        "match": [{"field": "title", "text": "x", "regex": True}],
        "exclude": [],
    }


def test_selector_index_picks_from_the_filtered_level() -> None:
    selector = ItemSelector(item_filter=_filter(includes=(FieldPattern("test dupe", field="title"),)), index=1)
    assert selector.select(ITEMS, name=None, kind="item", describe=dict, hint=None)["item_key"] == "1:1"


def test_selector_index_without_filters_picks_absolute_position() -> None:
    assert ItemSelector(index=3).select(ITEMS, name=None, kind="item", describe=dict, hint=None)["hint"] == "action"


def test_selector_index_out_of_range_reports_the_count() -> None:
    selector = ItemSelector(item_filter=_filter(includes=(FieldPattern("test dupe", field="title"),)), index=5)
    with pytest.raises(NotFoundError) as excinfo:
        selector.select(ITEMS, name=None, kind="item", describe=dict, hint=None)
    assert excinfo.value.code == "index_out_of_range"
    assert excinfo.value.details["candidates"] == 2


def test_selector_rejects_filters_that_match_nothing() -> None:
    selector = ItemSelector(item_filter=_filter(includes=(FieldPattern("nobody"),)))
    with pytest.raises(NotFoundError) as excinfo:
        selector.select(ITEMS, name=None, kind="item", describe=dict, hint=None)
    assert excinfo.value.code == "no_items_matched"
    assert "subtitle" in excinfo.value.details["available_fields"]


def test_selector_needs_a_name_or_an_index() -> None:
    with pytest.raises(UsageError):
        ItemSelector().select(ITEMS, name=None, kind="item", describe=dict, hint=None)


def test_selector_ambiguous_name_uses_the_working_hint() -> None:
    hint = "narrow with --match-subtitle, or drop the title and pass --index N"
    with pytest.raises(AmbiguousError) as excinfo:
        ItemSelector().select(ITEMS, name="Test Dupe", kind="item", describe=dict, hint=hint)
    assert excinfo.value.hint == hint


def test_unmatched_filters_are_named_in_warnings() -> None:
    item_filter = _filter(
        includes=(FieldPattern("test rapper"), FieldPattern("nobody")),
        excludes=(FieldPattern("test rapper"), FieldPattern("nope", field="title")),
    )
    # "nobody" alone matches nothing, but its include is ANDed with a filter that does
    # match; the caller only sees the rows the working filter selected.
    assert item_filter.warnings(ITEMS) == ["--match 'nobody' matched no item", "--exclude-title 'nope' matched no item"]


def test_warnings_name_a_custom_field_filter() -> None:
    item_filter = _filter(includes=(FieldPattern("img-none", field="image_key"),))
    assert item_filter.warnings(ITEMS) == ["--match-field image_key='img-none' matched no item"]
