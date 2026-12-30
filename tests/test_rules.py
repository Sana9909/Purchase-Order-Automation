from datetime import date
from decimal import Decimal as D

import pytest
from poauto.services.rules import dates, numbers, solve


@pytest.mark.parametrize("raw,want", [
    ("100", {D(100)}), ("1,000.50", {D("1000.50")}), ("1.000,50", {D("1000.50")}), ("1.000", {D(1000), D(1)}), ("1,000", {D(1000), D(1)}),
    ("2.50", {D("2.50")}), ("2,5", {D("2.5")}), ("1.234.567", {D(1234567)}), ("0.125", {D("0.125")}), ("€ 12,30", {D("12.30")}),
    ("1 000,00", {D(1000)}), ("1'000.00", {D(1000)}), ("-5", set()), ("12a", set()), ("1,00,000", {D(100000)}), ("1.00.0", set()), ("", set()), ("5.", set()),
])
def test_numbers(raw, want):
    assert numbers(raw) == want


@pytest.mark.parametrize("raw,order,want", [
    ("2027-03-04", None, {date(2027, 3, 4)}), ("04.03.2027", None, {date(2027, 3, 4)}), ("03/04/2027", None, {date(2027, 3, 4), date(2027, 4, 3)}),
    ("03/04/2027", "DMY", {date(2027, 4, 3)}), ("25/04/2027", None, {date(2027, 4, 25)}), ("4 March 2027", None, {date(2027, 3, 4)}),
    ("4. März 2027", None, {date(2027, 3, 4)}), ("March 4, 2027", None, {date(2027, 3, 4)}), ("31.02.2027", None, set()), ("soon", None, set()),
])
def test_dates(raw, order, want):
    assert dates(raw, order) == want


def test_line_arithmetic_settles_an_ambiguous_quantity():
    m = solve(numbers("1.000"), numbers("2,50"), numbers("2.500,00"), True)
    assert (m.qty, m.proven) == (D(1000), True)


def test_ambiguous_quantity_without_amount_is_not_guessed():
    assert solve(numbers("1.000"), numbers("2,50"), set(), False).problem[0] == "ambiguous_number"


def test_misread_quantity_breaks_the_line():
    assert solve({D(1000)}, {D("2.5")}, {D(250)}, True).problem[0] == "inconsistent_line"
