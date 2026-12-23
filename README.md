# Fakturama Image-to-Cash

One command reads an order image and creates a saved Order and a linked Invoice in Fakturama 2.2.1.

A Gemini model reads the image. Plain Python checks the numbers and then drives Fakturama with real mouse and keyboard input through Windows UI Automation. Everything typed is read back. If something looks wrong, the run stops with a screenshot instead of guessing.

[docs/Design.md](docs/Design.md) explains the decisions, [docs/PLAN.md](docs/PLAN.md) the details.

## Setup

You need Windows, [uv](https://docs.astral.sh/uv/) and Fakturama 2.2.1 in English with the light theme.

```powershell
uv sync
$env:GEMINI_API_KEY = "your key"
```

You can also put keys in a `keys.txt` file beside `main.py`, one per line. Git ignores that file.

## Run

Open Fakturama, close any unsaved tabs, then:

```powershell
uv run main.py samples/order.png                     # continue on the current database
uv run main.py samples/order.png --new-database      # start on a new, empty database
uv run main.py samples/order-shipping.png            # an order with shipping and an order discount
uv run main.py samples/order.png --fresh             # ask Gemini again, ignore the cached answer
uv run main.py samples/order.png --debug             # also log every click, key and table read
uv run main.py --from-json samples/order.json        # skip Gemini, use checked data
uv run pytest                                        # offline tests
```

The run minimizes the other windows and brings Fakturama to the front by itself. Don't touch the mouse or keyboard during a run. It takes about 3 minutes when the customer and products are new, and a little over 1 minute when they exist. The clipboard is overwritten.

The answers for both sample images are cached in `samples/`, so they run without a key. `order.png` is the order from the task. I made `order-shipping.png` to test step 4.2.

`--new-database` closes Fakturama, moves the `Database` folder to `Database.old-<time>` and starts Fakturama again, which then creates an empty database. Nothing is deleted. To go back, close Fakturama and rename the old folder to `Database`.

Each run writes its log and a screenshot to `runs/<time>/`.

### If it stops

| Message | What to do |
|---|---|
| The image couldn't be read | Correct `runs/<time>/review.json` and run it with `--from-json` |
| Close these tabs first | Close the unsaved tabs in Fakturama |
| ... already exists as PO000001 | The Order was saved before. If only the Invoice is missing, create it by hand from that Order. To start again on an empty database, use `--new-database` |
| Unexpected popup | Read it in Fakturama, close it, then start again |

Customers, products and VAT rates that were already saved are reused by the next run.

## Result

The sample order after a run, with the Order saved and open:

![Saved Order](docs/screenshots/order.png)

1. Reference and date from the image
2. Price mode Net
3. Customer selected through the Order, with two addresses
4. Both lines, with quantity, price, VAT and discount
5. Totals equal to the image: 570.00 + 108.30 = 678.30

The linked Invoice:

![Paid Invoice](docs/screenshots/invoice.png)

1. The Order's date, copied by the follow-up button
2. Paid, with the payment date and full amount from the image
3. The Invoice is listed as paid

An unexpected popup during a run. The program does not click it, it stops:

![Popup](docs/screenshots/popup.png)

1. The popup, with its text also in the log
2. The Order is not saved

## What was tested

In the real Fakturama, each finished with a saved Order and Invoice:

- the sample, starting from an empty database
- a new image with another layout, 3 products and 2 VAT rates, read by Gemini
- a second order for a known customer
- 6 lines with a repeated SKU, `100` beside `1001`, and names with `{ }`, `( )`, `&`, `%` and umlauts
- a US customer without a company, one address, SEPA Direct Debit
- Cash and unpaid orders
- shipping and an order discount, together and alone, with one and with two VAT rates, and with the discount printed only as an amount (28.50 and 50.00 off 570.00)

These stopped safely, as they should: the same order twice, a known customer with another delivery address, an unknown payment method, unsaved tabs, and an unexpected popup. When another window takes the front, the run minimizes it and continues, but the fourth time it stops, because someone is probably using the computer.

Not tested: the accuracy of the second model (`gemini-4-hydrogen` was busy every time), screen scaling other than 125%, and photographed or skewed images.

## What I skipped or did differently

- **Shipping on the Invoice (step 5.1):** Fakturama doesn't copy it from the Order, so the run types it again and checks the total.
- **Totals (step 4.3):** 1 cent of difference is accepted with a warning, because Fakturama rounds the VAT of each rate and of the shipping separately. 2 cents stop the run.
- **Order discount (step 4.2):** Fakturama only takes a percent, with 3 decimals. An amount like 50.00 is converted (8.772%). On orders above about 1,000 the percent can miss the amount by more than a cent, and then the run stops instead of saving a wrong total.
- **0% VAT:** refused before Fakturama is touched, because the brief only covers the "Standard rate" VAT code.
- **New Contact and New product (steps 2.5, 3.7):** opened with the green + of their lists. The links on the left can fail with an internal error after a customer was picked in the Order.
- **Payment method (step 2.10):** created before the new customer, not during it. An open customer tab doesn't show a new payment method.
- **Product search (step 3.3):** the full product list is compared instead. The search picks a product by itself when one result is left, even if the SKU is only similar.
- **E-mail:** Fakturama silently drops addresses with an unknown ending like `.test`, which the sample uses. The run logs a warning.
- **Currency:** Fakturama shows the symbol from the Windows settings (`$` on my machine), so only the numbers are compared.
- **A run can't continue from the middle.** It has to start again.

## If I had 3 more hours

1. **Check SKUs and names with a second model.** The sums catch a wrong number, but not a wrong letter. This is the biggest remaining risk.
2. **Continue a stopped run,** above all when the Order is saved but the Invoice isn't.
3. **Test more:** phone photos, other screen scaling, other Windows regions, dark theme.
