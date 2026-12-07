"""Temporal grammar: axes, half-open ranges, and the refusals.

The refusals matter as much as the parses. Guessing is what turns "I do not understand
this date" into "this statement is false", which is worse than an error.
"""

from __future__ import annotations

import pytest

from memory.temporal import (
    DEFAULT_TIME_KIND,
    TemporalQualifierError,
    TemporalRangeAxis,
    TimeKind,
    parse_qualifier,
    parse_range_literal,
    parse_temporal_filter,
    point_window,
)


def test_a_date_bound_stays_on_the_date_axis():
    window = parse_range_literal("[2026-06-10,2026-07-27)")
    assert window.axis is TemporalRangeAxis.DATE
    assert window.lower == "2026-06-10"
    assert window.upper == "2026-07-27"
    assert (window.lower_inclusive, window.upper_inclusive) == (True, False)
    assert window.is_empty is False


def test_an_instant_bound_is_canonicalized_and_stays_on_the_instant_axis():
    window = parse_range_literal("[2026-06-10T08:30:00+02:00,)")
    assert window.axis is TemporalRangeAxis.INSTANT
    assert window.lower == "2026-06-10T06:30:00.000000Z"
    assert window.upper is None


def test_mixing_a_date_bound_with_an_instant_bound_is_refused():
    with pytest.raises(TemporalQualifierError, match="different axes"):
        parse_range_literal("[2026-06-10,2026-07-27T00:00:00Z)")


def test_an_open_lower_bound_is_allowed():
    window = parse_range_literal("[,2026-07-27)")
    assert window.lower is None
    assert window.upper == "2026-07-27"


def test_a_range_with_no_bounds_is_refused():
    with pytest.raises(TemporalQualifierError, match="at least one bound"):
        parse_range_literal("[,)")


def test_a_half_open_range_meeting_itself_is_empty():
    assert parse_range_literal("[2026-07-27,2026-07-27)").is_empty is True
    assert parse_range_literal("(2026-07-27,2026-07-27]").is_empty is True


def test_a_closed_single_point_range_is_not_empty():
    assert parse_range_literal("[2026-07-27,2026-07-27]").is_empty is False


def test_a_reversed_range_is_empty():
    assert parse_range_literal("[2026-07-27,2026-06-10)").is_empty is True


def test_bare_point_means_true_from_then_on():
    window = point_window("2026-07-27", onward=True)
    assert (window.lower, window.upper) == ("2026-07-27", None)


def test_a_query_point_is_the_degenerate_closed_range():
    window = point_window("2026-07-28", onward=False)
    assert (window.lower, window.upper) == ("2026-07-28", "2026-07-28")
    assert (window.lower_inclusive, window.upper_inclusive) == (True, True)
    assert window.is_empty is False


def test_qualifier_kinds_are_parsed():
    assertion = parse_qualifier("@effective[2026-06-10,2026-07-27)")
    assert assertion.time_kind is TimeKind.EFFECTIVE
    assert assertion.source_text == "@effective[2026-06-10,2026-07-27)"


def test_a_qualifier_without_a_kind_defaults_to_valid():
    assertion = parse_qualifier("@2026-07-27")
    assert assertion.time_kind is DEFAULT_TIME_KIND


def test_colon_form_of_a_point_is_accepted():
    assertion = parse_qualifier("@effective:2026-07-27")
    assert assertion.time_kind is TimeKind.EFFECTIVE
    assert assertion.window.lower == "2026-07-27"
    assert assertion.window.upper is None


def test_an_unknown_kind_is_refused_rather_than_ignored():
    with pytest.raises(TemporalQualifierError, match="unknown time kind"):
        parse_qualifier("@asserted:2026-07-27")


def test_a_natural_language_bound_is_refused_not_guessed():
    with pytest.raises(TemporalQualifierError, match="not supported yet"):
        parse_qualifier('@effective:"June 2026"')


def test_a_compact_date_is_refused_because_it_would_break_ordering():
    with pytest.raises(TemporalQualifierError, match="unparseable bound"):
        parse_range_literal("[20260610,20260727)")


def test_asking_for_a_point_and_a_range_at_once_is_refused():
    with pytest.raises(TemporalQualifierError, match="not both"):
        parse_temporal_filter(valid_at="2026-07-01", valid_overlaps="[2026-01-01,)")


def test_a_kind_on_its_own_is_enough_criteria():
    temporal = parse_temporal_filter(time_kind="effective")
    assert temporal is not None
    assert temporal.kind is TimeKind.EFFECTIVE
    assert temporal.window is None


def test_no_temporal_criteria_yields_no_filter():
    assert parse_temporal_filter() is None


def test_an_unknown_time_kind_in_a_filter_is_refused():
    with pytest.raises(TemporalQualifierError, match="unknown time_kind"):
        parse_temporal_filter(time_kind="recorded")
