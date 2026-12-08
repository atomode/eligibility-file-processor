from datetime import date

import pytest

from eligibility import normalize as n


@pytest.mark.parametrize("raw,expected", [
    ("2026-01-01", date(2026, 1, 1)),
    ("01/01/2026", date(2026, 1, 1)),
    ("1/1/2026", date(2026, 1, 1)),
    ("20260101", date(2026, 1, 1)),
])
def test_dates_in_any_common_format(raw, expected):
    d, _, ok = n.parse_date(raw)
    assert ok and d == expected


def test_two_digit_birth_year_goes_back_a_century():
    d, _, _ = n.parse_date("3/4/58", past_only=True)
    assert d == date(1958, 3, 4)


def test_two_digit_coverage_year_stays_in_future():
    d, _, _ = n.parse_date("1/1/27")
    assert d == date(2027, 1, 1)


@pytest.mark.parametrize("raw", ["TBD", "13/45/1980", "1985-02-30"])
def test_garbage_dates_are_reported_not_guessed(raw):
    d, _, ok = n.parse_date(raw)
    assert d is None and ok is False


def test_blank_date_is_not_an_error():
    assert n.parse_date("  ") == (None, False, True)


@pytest.mark.parametrize("raw,expected", [
    ("912-34-5678", "912345678"), ("912345678", "912345678"), ("12345678", "012345678"),
])
def test_ssn(raw, expected):
    assert n.ssn(raw)[0] == expected


@pytest.mark.parametrize("raw,expected", [("7030", "07030"), ("07030", "07030"),
                                          ("02139-4307", "02139"), ("2139", "02139")])
def test_zip_restores_leading_zero_excel_dropped(raw, expected):
    assert n.zip_code(raw)[0] == expected


@pytest.mark.parametrize("raw,expected", [("Employee + Spouse", "ES"), ("family", "FAM"),
                                          ("EE", "EE"), ("Employee Only", "EE")])
def test_tier_aliases(raw, expected):
    assert n.tier(raw)[0] == expected


@pytest.mark.parametrize("raw,expected", [("O'BRIEN", "O'Brien"), ("mcdonald", "McDonald"),
                                          ("WALKER-HALL", "Walker-Hall"), (" Ana ", "Ana")])
def test_names(raw, expected):
    assert n.name(raw)[0] == expected


def test_plan_code_variants():
    assert n.plan_code("med ppo")[0] == "MED-PPO"
    assert n.plan_code("MED_HDHP")[0] == "MED-HDHP"
