# Fakturama Image-to-Cash: Design

## The idea

The program takes one order image and ends with a saved Order and a linked Invoice in Fakturama. The work is split in two:

1. An LLM reads the image, with one more try by a second model if the first answer fails the checks. The checks are plain Python.
2. Normal code drives Fakturama through Windows UI Automation (UIA), using real mouse and keyboard input. No LLM is involved in this part.

Everything typed is read back. If something looks wrong, the program takes a screenshot, writes a log and stops. This is accounting data, so stopping is better than guessing.

## What I found in Fakturama

I tried things on a running Fakturama 2.2.1 before choosing the design. These findings shaped it the most:

| What happens | What I do about it |
|---|---|
| UIA sees the tables as empty panes, because Fakturama paints them itself. | Copy the whole table with Ctrl+A, Ctrl+C and read the text. This includes rows that are scrolled out of view. |
| Ctrl+C on an empty table causes an "Internal Error". | Check the pixels of the first row before copying, scaled to the screen's DPI. |
| Setting Date or Net through UIA looks fine, then goes back to the old value. | Use real input, leave the field, then read it back. |
| Search matches parts of words, and the list updates a moment later. | Wait for two identical reads at least 1 second apart, then compare the exact columns. |
| The icons beside Addresses and Items have no names, and the green + next to them creates a new record. | Hover and read the tooltip ("Pick an address...") before clicking. |
| Documents can open showing only unpaid invoices, which hides Orders. | Clear the filter every time and check that it is clear. |
| The address box never shows the additional name, and hides the country for US addresses. | Compare the address part by part. Check the additional name in the Debtor editor. |
| Payment is a dropdown inside the Miscellaneous tab, not its own tab. | Look for it there. |
| The product selector picks a product by itself when a search leaves one result, even if the SKU is only similar. | Don't search there. Copy the full list and pick the exact SKU. |
| Saving a new Order fails if the delivery address tab is in front. There is no popup. | Switch to the invoice address tab first. After saving, check that the `*` on the tab is gone. |
| A new payment method doesn't show up in a customer tab that is already open. | Create the payment method first, then open the new customer. |
| The "New product" link on the left fails after a customer was picked in an Order. | Use the green + of the list instead. |
| A customer's e-mail with an unknown ending, like `.test`, is dropped on Save without a message. | Read it again after Save and log a warning. |

## Code layout

- `extract`: reads the image, checks the data and caches the result.
- `ui`: finds controls, types and reads tables.
- `guard`: watches for popups.
- `runlog`: the log file, and the error that stops a run.
- `main`: runs the workflow from Order to Invoice.
- `tests`: tests for the data checks, the popup guard and the comparisons. They don't need Fakturama.

Logs, screenshots and review files go into `runs/`, which is not committed.

## Reading the image

I send the image to `gemini-helium` at `high` detail and ask for JSON in a fixed schema. Fields that aren't in the image come back as `null`. Text is copied as written, except country names, which must match Fakturama's list. Numbers come back in one format, so `1.250,00 €` becomes `1250.00`. If a number is unclear, it is rejected. Requests use `store=False` because this is customer data.

Before Fakturama is touched, Python checks that:

- there is at least one line, and the reference, SKU, description, ZIP, city, customer name and payment method are filled in
- quantity is above 0, price is not negative, discount is 0 to 100, and VAT is above 0%
- quantity × price, less the discount, gives each line total
- the lines add up to the net total, and net plus VAT gives the gross total (VAT may be rounded per line or per rate, as real invoices do both)
- dates are real, and a PAID order has a payment date

The maths uses `Decimal` and rounds half up, like Fakturama.

A wrong answer and no answer are handled differently.

**Wrong answer.** If the data fails a check, `gemini-4-hydrogen` gets one try at `ultra_high` detail and is told what went wrong.

**No answer.** If Google is busy or the call times out, the program tries the next API key at once, up to 3 keys, and then does the same with the other model. If nothing answers, it waits 2 seconds and goes round again, then 4, then 8. It gives up after 4 rounds or 3 minutes. I limit it to 3 keys because when Google is busy, more keys rarely help.

Some errors have their own rule:

- A key that is refused is dropped for the rest of the run.
- When a rate limit is reached, it switches to the other model on the same key, because each model has its own limit. It doesn't move to another key, because Google's terms forbid getting around limits.
- Any error it doesn't recognise stops the run.

If both answers fail the checks, or nobody answers, the program saves what it has and the reason to `review.json`. A person can fix or fill in the file and continue with `--from-json`, which runs the same checks again. Results that pass are cached by image, model, prompt and schema, and checked again when loaded, so repeat runs don't call the API.

The weak spot is text. The maths can catch a wrong number, but not a wrong SKU or company name. It can also miss a number format misread the same way everywhere, such as `1.000` read as `1`. The program prints what it read at the start so a person can spot this.

## Driving Fakturama

**Finding controls.** I search only inside the active tab, by name, by the label next to the field, or by tooltip. Click positions come from the control's current place on screen, so nothing is hardcoded. Before typing, the program checks that the right field has focus. Text is sent as Unicode characters, so symbols like `{}` and a non-English keyboard layout cause no trouble. Two clicks on the same spot are at least 0.6 seconds apart, so Windows doesn't see a double-click. Otherwise the program waits for conditions, not for fixed times.

**Reading tables.** The program checks that no filter is on and that the first row isn't empty. Then it copies the table and confirms that the clipboard really changed. A failed copy is an error. It is never treated as "no rows", because that could create a duplicate customer.

**Popups.** A background thread looks for new Fakturama windows every 200 ms. It only reports them and never clicks. There are two reasons: the "Save Parts" popup has OK as its default button, so closing it blindly could save bad data, and two threads using the mouse and keyboard would get in each other's way.

The main thread checks for popups before and after each action:

- A popup it opened itself is fine. Error popups and normal ones like "Select the address" have the same window type, so only the main thread knows which one it expects.
- "Net values are used!" is closed with OK.
- Anything else stops the run, with a screenshot and the popup's text in the log.

At the start, and whenever another window comes in front, the program minimizes the other windows and brings Fakturama back. Windows refuses this to a program that sent no input, so it first presses a key that does nothing. If Fakturama still isn't in front after 2 seconds, or another window comes in front a fourth time, it stops: someone is probably using the computer.

## The workflow

1. **Check first.** One Fakturama is running, with no popups or unsaved tabs, and this Cust.Ref. isn't already in Documents.
2. **Open the Order.** Keep the proposed number. Set the date, Cust.Ref., Net and With VAT. This tab stays open until the Order is saved.
3. **Customer.** Search from the Order and compare company, first name, last name, ZIP and city.
   - One match: select it and check both addresses.
   - More than one, or a conflict: stop.
   - None: create the payment method if it's missing, then the Debtor. Save, then select it from the Order.
4. **Products, in image order.** Read the full product list and look for the exact SKU. If it's missing, make sure the VAT rate exists, create the product, then select it from the Order. The product's gross price is the net price plus VAT, without the line discount. Then fill in quantity, price, VAT and discount, and check the line.
5. **Save the Order.** Read everything again, save once and find the Order in Documents. Then click Invoice under "Create a follow-up document". The toolbar's Invoice button would lose the link to the Order.
6. **Finish the Invoice.** Check what was copied over and the payment method. If the order is PAID, tick paid and set the date and full amount. If not, leave it unticked. Save once, then check that the Invoice is right and the Order is still open. The two share a Cust.Ref., so I find each by its own number.

## Edge cases

- **Same order sent twice:** stopped at step 1.
- **Run fails halfway:** customers, products and VAT rates already saved are reused next time. The unsaved Order stays open for someone to look at.
- **Different delivery address:** saved as a second address on a new customer. For an existing customer, the run stops, because changing their record is a business decision.
- **Similar SKUs (`100` and `1001`):** only an exact match counts.
- **Existing product with another price or description:** reused and logged. The price is set on the order line anyway.
- **Euro order shown with `$`:** the symbol comes from Windows settings, so I compare the numbers.
- **Credit note:** negative prices are refused before Fakturama is touched.

## What I decided against

- **An LLM clicking through the UI:** slow, costly and not the same every run.
- **OCR on Fakturama's tables:** copying gives the exact text.
- **Windows OCR as a backup for the image:** it got 26 of 28 fields on the clean sample and 20 of 28 on a photo-like copy. It read `CHR-ERG-01` as `CHR-ERG-OI`, which the maths can't catch.
- **Zooming into parts of the image:** a wrong SKU doesn't fail any check, so nothing would trigger the zoom. I'd add it only if real orders fail at `ultra_high`.
- **Asking the model how sure it is:** those scores aren't reliable.
- **Two models on every order:** doubles the cost, but it's the best next step for catching wrong SKUs and names.
- **An LLM deciding what to do with unknown popups:** stopping is already safe. If I added it, it could only choose Stop or Cancel.
- **Writing to the database:** skips Fakturama's own rules, and the task asks for UI automation.

## Limits and next steps

The sample runs from the image to a paid Invoice on an empty database, in about 3 minutes. An image with another layout, 3 products and 2 VAT rates worked too. The README lists everything that was tested.

`gemini-4-hydrogen` was busy every time I tried, so I couldn't measure how well it reads.

This version doesn't support order-level shipping or discounts (it refuses those orders), dark theme, a non-English Fakturama, or continuing a stopped run from the middle. It also overwrites the clipboard.

With 3 more hours, I'd add shipping and order discounts, a second model to double-check SKUs and names, resuming a stopped run, and dark theme. I'd also test with crooked phone photos and other regional settings.
