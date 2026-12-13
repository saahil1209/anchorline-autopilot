"""SPEC §10 numberGuard: every number in the summary must match the day's data at the precision shown."""
import pytest

from autopilot.numberguard import check_summary, extract_numbers

KNOWN = {100840.37, 0.84, 3, 2, 20, 0.5, 12, 2026, 16, 15}


@pytest.mark.parametrize("text,expected", [
    ("Equity $100,840 (+0.84%).", [100840.0, 0.84]), ("3 of 20 trades", [3.0, 20.0]), ("up 1,234.50 or -2.5%", [1234.5, 2.5]),
    ("no numbers here", []), ("Beat SPY by 0.5 points", [0.5]),
])
def test_extract_numbers(text, expected):
    assert extract_numbers(text) == expected


def test_a_summary_using_only_known_numbers_passes_at_the_precision_shown():
    assert check_summary("Equity is $100,840, up 0.84%, with 3 of 20 trades done.", KNOWN) == []
    assert check_summary("Equity is about $100,840.4", KNOWN) == []


def test_an_invented_number_is_caught():
    assert check_summary("Equity is $100,840, up 1.84%.", KNOWN) == ["1.84"]


def test_rounding_to_the_precision_shown_is_allowed_but_not_beyond_it():
    assert check_summary("Equity is $100,840.37.", KNOWN) == []
    assert check_summary("Equity is $100,841.", KNOWN) == ["100841"]


def test_a_number_is_not_matched_loosely():
    assert check_summary("That is 21 trades.", KNOWN) == ["21"]
