"""The comparisons in main.py. Fakturama is not needed."""

from datetime import date
from decimal import Decimal

import pytest

import main
import runlog
from extract import Address, from_json
from runlog import Stop

BOX = "Northstar Office GmbH\nMarta Klein\nFriedrichstrasse 88\nDE-10117 Berlin\nGermany"
VAT_CELL = "VAT taxValue: [0.19] salesEqualizationTax: [null] code: [S] name: [VAT 19%]"


def address(**changes):
    parts = {"additional_name": None, "street": "Main 1", "address_specification": None,
             "district": None, "zip": "10117", "city": "Berlin", "country": "Germany"}
    return Address(**{**parts, **changes})


def test_address_parts_are_found():
    assert main.missing_parts(BOX, ["Northstar Office GmbH", "10117", "Berlin", None]) == []


@pytest.mark.parametrize("part", ["Friedrichstrasse 8", "1011", "Hamburg"])
def test_similar_address_parts_are_missing(part):
    assert main.missing_parts(BOX, [part]) == [part]


def test_same_place():
    assert main.place(address()) == main.place(address(district="Mitte"))
    assert main.place(address()) != main.place(address(street="Main 2"))


def test_copied_cells():
    assert main.vat_of(VAT_CELL) == 19
    assert main.shown_date("Tue Jul 14 00:00:00 GMT+02:00 2026") == f"{date(2026, 7, 14):%b %d %Y}"
    assert main.discount_of(["2.00", "A", "null", "", "", VAT_CELL, "USD 250", "-0.1", "USD 450"]) == 10


def test_line_is_compared_with_the_image():
    item = type("Item", (), dict(sku="A", quantity=Decimal(2), unit_price=Decimal("250.00"), vat=Decimal(19),
                                 discount=Decimal(10), line_total=Decimal("450.00")))
    row = ["2.00", "A", "null", "Chair", "", VAT_CELL, "USD 250", "-0.1", "USD 450"]
    main.check_line(row, item, 1)
    with pytest.raises(Stop, match="line 1"):
        main.check_line(["3.00", *row[1:]], item, 1)


def test_unknown_payment_method_is_not_created():
    with pytest.raises(Stop, match="Cheque"):
        main.create_payment("Cheque")


def test_debug_steps_are_logged_only_with_debug(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runlog, "RUN", tmp_path)
    runlog.debug("hidden")
    monkeypatch.setattr(runlog, "DEBUG", True)
    runlog.debug("shown")
    assert "hidden" not in (output := capsys.readouterr().out) and "shown" in output


def test_a_half_copied_item_table_is_read_again(monkeypatch, tmp_path, capsys):
    whole = ["x"] * (main.TOTAL + 1)
    copies = [[["x"]], [whole]]
    monkeypatch.setattr(runlog, "RUN", tmp_path)
    monkeypatch.setattr(main, "items_table", lambda: None)
    monkeypatch.setattr(main.ui, "read_rows", lambda grid, item_table: copies.pop(0))
    assert main.read_lines(1) == [whole]
    assert "RETRY" in capsys.readouterr().out


@pytest.mark.parametrize("percent, shown", [
    ("0", "0%"), ("5.00", "-5%"), ("10", "-10%"), ("5.5", "-5.5%"), ("12.5", "-12.5"), ("10.25", "-10.2"),
    ("8.772", "-8.77"), ("0.123", "-0.12"),
])
def test_order_discount_as_fakturama_shows_it(percent, shown):
    assert main.shown_discount(Decimal(percent)) == shown


@pytest.fixture
def total_field(monkeypatch, tmp_path):
    """Fakturama shows the total 205.48."""
    monkeypatch.setattr(runlog, "RUN", tmp_path)
    monkeypatch.setattr(main.ui, "field", lambda *args: None)
    monkeypatch.setattr(main.ui, "value", lambda control: "$205.48")
    monkeypatch.setattr(main.ui.time, "monotonic", iter(range(0, 1000, 10)).__next__)


@pytest.mark.parametrize("wanted, warns", [("205.48", False), ("205.47", True), ("205.49", True)])
def test_one_cent_of_rounding_is_accepted_with_a_warning(total_field, capsys, wanted, warns):
    assert main.confirm_total("Total", Decimal(wanted)) == Decimal("205.48")
    assert ("WARNING" in capsys.readouterr().out) == warns


@pytest.mark.parametrize("wanted", ["205.46", "205.50"])
def test_two_cents_stop(total_field, wanted):
    with pytest.raises(Stop, match="instead of"):
        main.confirm_total("Total", Decimal(wanted))


@pytest.mark.parametrize("delivery", ["none", "same", "other"])
def test_a_missing_invoice_address_stops_the_run(monkeypatch, delivery):
    order = from_json(runlog.ROOT / "samples" / "order.json")
    if delivery != "other":
        order.delivery = None if delivery == "none" else order.billing
    monkeypatch.setattr(main.ui, "editor", lambda: None)
    monkeypatch.setattr(main.ui, "find", lambda *args: None)
    with pytest.raises(Stop, match="Invoice addr."):
        main.check_addresses(order)


def test_a_field_may_be_expected_to_show_nothing(monkeypatch):
    confirmed = []
    monkeypatch.setattr(main.ui, "field", lambda *args, **kwargs: type("Field", (), {"NativeWindowHandle": 0}))
    monkeypatch.setattr(main.ui, "wait", lambda *args: True)
    for step in ("click", "press", "type_text"):
        monkeypatch.setattr(main.ui, step, lambda *args: None)
    monkeypatch.setattr(main.ui, "confirm", lambda label, wanted, index: confirmed.append(wanted))
    main.ui.set_text("Discount", "0", shown="")
    main.ui.set_text("Discount", "5")
    assert confirmed == ["", "5"]
