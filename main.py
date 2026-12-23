"""Turn one order image into a saved Order and a linked Invoice in Fakturama."""

import argparse
import re
import sys
import traceback
from decimal import Decimal

import database
import runlog
import ui
from extract import cents, extract, from_json
from runlog import RUN, Stop, log, stop

PAYMENT_CODES = {"Bank Transfer": "Credit transfer", "Credit Card": "Credit card",
                 "SEPA Direct Debit": "SEPA direct debit"}
PAYMENT_CODE_LABEL = "!editorPaymentPaymentcode!"  # Fakturama really shows this text
STANDARD_RATE = "S (Standard rate)"
CENT = Decimal("0.01")
FREE_SHIPPING, SHIPPING = "Free of shipping costs", "Shipping costs"
OPEN_ORDER, PAID_INVOICE = "COMMAND_ORDER_PENDING", "COMMAND_CHECKED"


# ---------- documents ----------

def documents(kind):
    """Rows of all "Orders" or all "Invoices". The list may open with another filter."""
    area = ui.open_list("Documents")
    ui.search(area, "")
    entry = ui.find("TreeItem", kind, area)
    if not entry:
        return []  # the tree shows a kind only when such a document exists
    ui.click(entry)
    ui.wait(lambda: ui.find("Text", kind, area), f"the filter '{kind}'")
    names = ("icon", "number", "date", "customer", "reference", "state", "total", "printed")
    return [dict(zip(names, row)) for row in ui.read_stable(ui.table(area))]


def saved_document(kind, number, order, state, total):
    """Prove that the document is in the list with the right values."""
    rows = ui.wait(lambda: [row for row in documents(kind) if row["number"] == number],
                   f"{number} in the list {kind}", 20)
    if len(rows) != 1:
        stop(f"{number} is listed {len(rows)} times")
    row = rows[0]
    wrong = [text for text, ok in {
        f"reference {row['reference']}": row["reference"] == order.reference,
        f"total {row['total']}": cents(ui.to_number(row["total"])) == total,
        f"state {row['state']}": (row["state"] == state),
    }.items() if not ok]
    if wrong:
        stop(f"{number} was saved with a wrong {', '.join(wrong)}")
    return row


def shown_date(text):
    """'Tue Jul 14 00:00:00 GMT+02:00 2026' becomes 'Jul 14 2026'."""
    words = text.split()
    return f"{words[1]} {words[2]} {words[-1]}"


# ---------- start ----------

def preflight(order):
    ui.connect()
    ui.stop_if_unfinished()
    for kind in ("Orders", "Invoices"):
        for row in documents(kind):
            if row["reference"] == order.reference:
                stop(f"{order.reference} already exists as {row['number']}")


def open_order(order):
    ui.click(ui.need("Button", "Create: New Order"))
    ui.wait(lambda: ui.tab_title() == "New Order", "the New Order tab")
    ui.set_date("Date", order.order_date)
    ui.set_text("Cust.Ref.", order.reference)
    ui.pick("Date", "Net")  # the price mode has no label of its own, it is beside the date
    check_header(order)
    return ui.value(ui.field("No."))


def check_header(order):
    ui.confirm("Cust.Ref.", order.reference)
    ui.confirm("Date", "Net", "ComboBox")
    ui.confirm("VAT", "With VAT", "ComboBox")
    ui.need("Text", "Total Net", ui.editor())  # shows that Net is really active


# ---------- customer ----------

def resolve_debtor(order):
    if not select_debtor(order):
        method = find_payment(order.payment.method) or create_payment(order.payment.method)
        create_debtor(order, method)
        ui.go_to_tab("New Order")
        if not select_debtor(order):
            stop("the new customer can't be selected from the Order")
    check_addresses(order)


def select_debtor(order):
    """Select the customer in the Order. Returns False if there is no exact match."""
    person = order.debtor
    wanted = [person.first_name, person.last_name, person.company,
              order.billing.zip, order.billing.city]
    with ui.popup("Select the address") as window:
        ui.click(ui.icon("Addresses", "Pick an address"))
        popup = window()
        grid = ui.table(popup)
        ui.search(popup, person.company or person.last_name)
        rows = ui.read_stable(grid)
        matches = [i for i, row in enumerate(rows) if row[1:6] == [text or "null" for text in wanted]]
        if len(matches) > 1:
            stop(f"{len(matches)} customers match {person.company or person.last_name}")
        if matches:
            ui.select_row(grid, matches[0], rows[matches[0]])
        ui.click(ui.need("Button", "OK" if matches else "Cancel", popup))
    log("customer selected" if matches else "customer not found")
    return bool(matches)


def find_payment(method):
    """The description of an existing payment method (dropdowns show it), or None."""
    area = ui.open_list("terms of payment")
    ui.search(area, method)
    grid = ui.table(area)
    rows = ui.read_stable(grid)
    matches = [i for i, row in enumerate(rows) if row[1] == method]
    if not matches:
        return None
    if len(matches) > 1:
        stop(f"payment method '{method}' exists {len(matches)} times")
    if method in PAYMENT_CODES:
        ui.open_row(grid, matches[0], method)
        ui.confirm(PAYMENT_CODE_LABEL, PAYMENT_CODES[method], "ComboBox")
        ui.close_tab(method)
    return rows[matches[0]][2]


def create_payment(method):
    if method not in PAYMENT_CODES:
        stop(f"no payment code is known for the new method '{method}'")
    ui.new_record("terms of payment", "New Term of Payment")
    ui.set_text("Name", method)
    ui.set_text("Description", method)
    ui.pick(PAYMENT_CODE_LABEL, PAYMENT_CODES[method])
    for label in ("Cash discount", "Discount Days", "Net Days"):
        ui.confirm(label, Decimal(0))
    ui.save()
    ui.close_tab(method)
    return method


def create_debtor(order, payment):
    person, delivery = order.debtor, order.delivery
    second_address = delivery and place(delivery) != place(order.billing)
    ui.new_record("Debtors", "New Debtor")
    fill({"Company": person.company, "First Name Last Name": person.first_name})
    if person.last_name:
        ui.set_text("First Name Last Name", person.last_name, index=1)
    if person.salutation:
        ui.pick("Salutation", person.salutation)

    fill_address(order.billing, ["Invoice addr."] if second_address else ["Invoice addr.", "Delivery addr."])
    fill({"E-Mail": person.email, "Telephone": person.phone})
    if second_address:
        ui.click(ui.need("Button", "+", ui.editor()))
        ui.need("TabItem", "additional address #1", ui.editor())
        fill_address(delivery, ["Delivery addr."])

    ui.click(ui.need("TabItem", "Miscellaneous", ui.editor()))
    ui.field("Alias name")
    fill({"Alias name": person.alias})
    ui.confirm("Discount", Decimal(0))
    ui.pick("Net or Gross", "Net")
    ui.pick("Payment", payment)
    ui.save()
    if person.email:
        check_email(person.email)
    ui.close_tab(ui.tab_title())


def check_email(email):
    """Fakturama silently drops an e-mail with an unknown ending, like ".test".

    The Order and Invoice don't use it, so a warning is enough.
    """
    ui.click(ui.need("TabItem", "Addresses", ui.editor()))
    ui.click(ui.need("TabItem", "Main address", ui.editor()))
    if ui.value(ui.field("E-Mail")) != email:
        log(f"WARNING: Fakturama did not store the e-mail {email}")


def place(address):
    """What makes two printed addresses the same place."""
    return address.additional_name, address.street, address.zip, address.city, address.country


def fill(fields):
    for label, text in fields.items():
        if text:
            ui.set_text(label, text)


def fill_address(address, roles):
    fill({"additional name": address.additional_name, "Street": address.street,
          "Address specification": address.address_specification, "district": address.district})
    ui.set_text("ZIP - City", address.zip)
    ui.set_text("ZIP - City", address.city, index=1)
    ui.pick("Country", address.country)
    with ui.popup("") as window:  # the small list of roles has no title
        ui.click(ui.field("address type", "Button"))
        popup = window()
        for role in roles:
            ui.click(ui.need("CheckBox", role, popup))
        ui.click(ui.field("additional name"))  # clicking elsewhere closes it
    ui.confirm("address type", ",".join(roles))


def check_addresses(order):
    """Compare the printed parts with the address boxes of the Order or Invoice.

    Fakturama formats the address itself and never shows the additional name.
    """
    printed = [("Invoice addr.", order.billing, order.debtor.company or order.debtor.last_name)]
    if order.delivery:
        printed.append(("Delivery addr.", order.delivery, None))
    for tab, address, name in printed:
        entry = ui.find("TabItem", tab, ui.editor())
        if not entry:
            if tab == "Delivery addr." and place(order.delivery) == place(order.billing):
                continue  # one address with both roles has only one tab
            stop(f"the customer has no '{tab}'")
        ui.click(entry)
        box = ui.wait(lambda: ui.find("Tab", tab, ui.editor()), f"the tab '{tab}'")
        shown = ui.value(ui.need("Edit", "", box))
        country = None if address.country == "United States" else address.country  # never shown
        missing = missing_parts(shown, [name, address.street, address.zip, address.city, country])
        if missing:
            stop(f"'{tab}' in Fakturama doesn't show {', '.join(missing)}")
    ui.click(ui.need("TabItem", "Invoice addr.", ui.editor()))


def missing_parts(shown, parts):
    shown = " ".join(shown.split())
    return [part for part in parts
            if part and not re.search(rf"(?<!\w){re.escape(part)}(?!\w)", shown)]


# ---------- products ----------

def add_items(order):
    for number, item in enumerate(order.items, 1):
        if not select_product(item, number):
            create_product(item, ensure_vat(item.vat))
            ui.go_to_tab("New Order")
            if not select_product(item, number):
                stop(f"the new product {item.sku} can't be selected from the Order")
        fill_line(item, number)


def select_product(item, number):
    """Add the product to the Order. Returns False if the SKU doesn't exist.

    The search box is never used: it picks a product by itself as soon as one is left,
    even when the SKU is only similar.
    """
    with ui.popup("Select a product") as window:
        ui.click(ui.icon("Items", "Pick an item"))
        popup = window()
        grid = ui.table(popup)
        rows = ui.read_stable(grid)
        matches = [i for i, row in enumerate(rows) if row[0] == item.sku]
        if len(matches) > 1:
            stop(f"{len(matches)} products have the SKU {item.sku}")
        if matches:
            row = rows[matches[0]]
            if vat_of(row[5]) != item.vat:
                stop(f"{item.sku} has {vat_of(row[5])}% VAT in Fakturama, the image says {item.vat}%")
            if row[1] != item.description:
                log(f"{item.sku} is called '{row[1]}' in Fakturama, using it anyway")
            ui.select_row(grid, matches[0], row)
        ui.click(ui.need("Button", "OK" if matches else "Cancel", popup))
    log(f"line {number}: {item.sku} " + ("selected" if matches else "not found"))
    return bool(matches)


def vat_of(cell):
    """A copied VAT cell is a long text with 'taxValue: [0.19]'."""
    return Decimal(re.search(r"taxValue: \[([\d.]+)\]", cell)[1]) * 100


def ensure_vat(rate):
    """Return the description of the VAT rate (dropdowns show it). Create it if missing."""
    name = f"VAT {rate.normalize():f}%"
    area = ui.open_list("VATs")
    ui.search(area, name)
    grid = ui.table(area)
    rows = ui.read_stable(grid)
    matches = [i for i, row in enumerate(rows) if row[1] == name]
    if len(matches) > 1:
        stop(f"'{name}' exists {len(matches)} times")
    if matches:
        row = rows[matches[0]]
        ui.open_row(grid, matches[0], name)
        ui.confirm("Value", rate)
        ui.confirm("VAT code (E-Invoice)", STANDARD_RATE, "ComboBox")
        ui.close_tab(name)
        return row[2]

    ui.new_record("VATs", "New TAX Rate")
    ui.set_text("Name", name)
    ui.set_text("Description", name)
    ui.set_text("Value", rate)
    ui.confirm("VAT code (E-Invoice)", STANDARD_RATE, "ComboBox")
    ui.save()
    ui.close_tab(name)
    return name


def create_product(item, vat):
    ui.new_record("Products", "New product")
    ui.set_text("Item Number", item.sku)
    ui.set_text("Name", item.description)
    ui.set_text("Description", item.description)
    ui.set_text("Price (gross)", cents(item.unit_price * (1 + item.vat / 100)))
    ui.pick("VAT", vat)
    ui.confirm("cost price (net)", Decimal(0))
    ui.confirm("Stock", Decimal(0))
    ui.save()
    ui.close_tab(ui.tab_title())


# ---------- order lines and totals ----------

QUANTITY, SKU, VAT, PRICE, DISCOUNT, TOTAL = 0, 1, 5, 6, 7, 8  # copied columns


def items_table():
    return ui.field("Items", "Pane", index=1)  # the first pane is only a frame


def read_lines(count):
    """Copy the item table. If Ctrl+A gets lost, only one cell is copied: try again."""
    for _ in range(3):
        rows = ui.read_rows(items_table(), item_table=True)
        if len(rows) == count and all(len(row) > TOTAL for row in rows):
            return rows
        log(f"RETRY: copied {len(rows)} lines instead of {count}, or not whole lines")
    stop(f"the document shows {len(rows)} lines instead of {count}: {rows}")


def fill_line(item, number):
    """Fill the newest line: type the cells that are wrong, then read the line again.

    Fakturama can lose a value typed right after a product was added, so try 3 times.
    """
    grid = items_table()
    ui.wait_for_cell_editor(grid)
    # The price comes from the rounded gross price: it can show 19.99 and be 19.9916.
    ui.set_cell(grid, number, PRICE, item.unit_price)
    for attempt in range(3):
        row = read_lines(number)[-1]
        wrong = {column: value for column, value, shown in (
            (QUANTITY, item.quantity, ui.to_number(row[QUANTITY])),
            (DISCOUNT, item.discount, discount_of(row)),
        ) if shown != value}
        if not wrong and cents(ui.to_number(row[TOTAL])) != item.line_total:
            wrong = {PRICE: item.unit_price}
        if not wrong:
            break
        if attempt:
            log(f"RETRY: line {number} lost a typed value, typing it again")
        for column, value in wrong.items():
            ui.set_cell(grid, number, column, value)
    check_line(row, item, number)


def discount_of(row):
    """10% is copied as -0.1."""
    return abs(ui.to_number(row[DISCOUNT])) * 100


def check_line(row, item, number):
    shown = (row[SKU], ui.to_number(row[QUANTITY]), ui.to_number(row[PRICE]), vat_of(row[VAT]),
             discount_of(row), cents(ui.to_number(row[TOTAL])))
    wanted = (item.sku, item.quantity, item.unit_price, item.vat, item.discount, item.line_total)
    if shown != wanted:
        stop(f"line {number} shows {[str(v) for v in shown]} instead of {[str(v) for v in wanted]}")


def shown_discount(percent):
    """How the order's Discount field shows it: it cuts off everything after 5 characters."""
    return f"-{percent.normalize():f}%"[:5] if percent else "0%"


def enter_charges(order):
    """Type the discount and shipping of the whole order, if they are not there yet."""
    discount = shown_discount(order.discount_percent)
    if ui.value(ui.field("Discount")) != discount:
        ui.confirm("Discount", "0%")  # typing over another discount can leave a digit behind
        ui.set_text("Discount", f"{order.discount_percent.normalize():f}", shown=discount)
    if order.shipping and ui.to_number(ui.value(ui.field("Shipping", index=1))) != order.shipping:
        ui.set_text("Shipping", SHIPPING)
        ui.set_text("Shipping", order.shipping, index=1)


def confirm_total(label, wanted):
    """Compare a total with the image and return what Fakturama shows.

    Fakturama rounds the VAT of each rate and of the shipping apart, so it can be 1 cent off.
    """
    shown = lambda: ui.to_number(ui.value(ui.field(label)))
    if abs(shown() - wanted) > CENT:
        ui.confirm(label, wanted)  # waits a little, then stops the run
    if shown() != wanted:
        log(f"WARNING: '{label}' is {shown()} in Fakturama and {wanted} in the image (rounding)")
    return shown()


def check_document(order):
    """Everything that an Order and its Invoice have in common, read again before saving.

    Returns the total that Fakturama shows.
    """
    check_header(order)
    check_addresses(order)
    rows = read_lines(len(order.items))
    for number, (row, item) in enumerate(zip(rows, order.items), 1):
        check_line(row, item, number)
    ui.confirm("Discount", shown_discount(order.discount_percent))
    ui.confirm("Shipping", SHIPPING if order.shipping else FREE_SHIPPING, "ComboBox")
    ui.confirm("Shipping", order.shipping or Decimal(0), index=1)
    ui.confirm("Total Net", order.lines_total)  # before the order discount and the shipping
    confirm_total("VAT", order.vat_total)
    return confirm_total("Total", order.gross_total)


# ---------- save, invoice, verify ----------

def save_order(order, number):
    enter_charges(order)
    ui.confirm_date("Date", order.order_date)
    total = check_document(order)
    ui.save()
    row = saved_document("Orders", number, order, OPEN_ORDER, total)
    wanted = f"{order.order_date:%b %d %Y}"
    if shown_date(row["date"]) != wanted:
        stop(f"{number} was saved with the date {shown_date(row['date'])} instead of {wanted}")
    return total


def make_invoice(order, order_number):
    ui.go_to_tab(order_number)
    follow_up = ui.need("Group", "Create a follow-up document", ui.editor())
    ui.click(ui.need("Button", "Invoice", follow_up))  # the toolbar's button would lose the link
    ui.wait(lambda: ui.tab_title().lstrip("*") == "New Invoice", "the New Invoice tab")
    number = ui.value(ui.field("No."))

    method = order.payment.method
    if ui.value(ui.field("paid", "ComboBox")) != method:
        description = find_payment(method) or stop(f"payment method '{method}' doesn't exist")
        ui.go_to_tab("New Invoice")
        ui.pick("paid", description)
        method = description
    enter_charges(order)  # Fakturama does not copy the shipping to the Invoice
    if order.payment.paid:
        ui.click(ui.need("CheckBox", "paid", ui.editor()))
        ui.set_date("at", order.payment.date)

    total = check_document(order)
    ui.confirm_date("Order Date", order.order_date)
    ui.confirm("paid", method, "ComboBox")
    if order.payment.paid:
        ui.confirm_date("at", order.payment.date)
        ui.confirm("Value", total)
    ui.save()
    return number


def verify(order, order_number, invoice_number, total):
    state = PAID_INVOICE if order.payment.paid else "COMMAND_ERROR"
    saved_document("Invoices", invoice_number, order, state, total)
    saved_document("Orders", order_number, order, OPEN_ORDER, total)


# ---------- run ----------

def show(order):
    """Print what was read, so a person can spot a wrong name or SKU."""
    log(f"order {order.reference} of {order.order_date}, {order.payment.method}, {order.payment.status}")
    log(f"customer: {', '.join(str(v) for v in order.debtor.model_dump().values() if v)}")
    for item in order.items:
        log(f"item: {item.quantity} x {item.sku} {item.description}, {item.unit_price} net, "
            f"-{item.discount}%, VAT {item.vat}% = {item.line_total}")
    if order.discount_percent or order.shipping:
        log(f"whole order: -{order.discount_percent}%, shipping {order.shipping or 0} net")
    log(f"total: {order.net_total} + {order.vat_total} = {order.gross_total} {order.currency or ''}")


def run(order, new_database=False):
    show(order)
    if new_database:
        database.start_new()
    preflight(order)
    order_number = open_order(order)
    resolve_debtor(order)
    add_items(order)
    total = save_order(order, order_number)
    invoice_number = make_invoice(order, order_number)
    verify(order, order_number, invoice_number, total)
    ui.screenshot("done")
    log(f"done: Order {order_number} and Invoice {invoice_number}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", nargs="?", help="the order image")
    parser.add_argument("--from-json", metavar="FILE", help="use data corrected by hand")
    parser.add_argument("--fresh", action="store_true", help="ignore the cached answer")
    parser.add_argument("--new-database", action="store_true",
                        help="start with an empty database, the old one is moved aside")
    parser.add_argument("--debug", action="store_true", help="log every click, key and table read")
    args = parser.parse_args()
    runlog.DEBUG = args.debug
    sys.stdout.reconfigure(errors="replace")  # a console may not know every character
    if not args.image and not args.from_json:
        parser.error("give an image or --from-json FILE")

    try:
        order = from_json(args.from_json) if args.from_json else extract(args.image, args.fresh)
        run(order, args.new_database)
    except Stop as error:
        log(f"STOPPED: {error}")
    except Exception:
        log(f"STOPPED by a bug: {traceback.format_exc()}")
    else:
        return 0
    finally:
        ui.disconnect()
    # Nothing here may click or wait: the popup must stay open for the person to see.
    if ui.guard:
        ui.screenshot("stopped")
    log(f"see {RUN}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
