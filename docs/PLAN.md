# Implementation Plan: Fakturama Image-to-Cash

Goal: one command turns an order image into a saved Order and a linked Invoice in Fakturama 2.2.1, with every step checked. [Design.md](Design.md) explains the reasons behind the design; this file says what to build and in what order.

## 1. Overview

1. An LLM turns the image into structured data. A second model gets one more try if the first answer fails the checks.
2. Plain Python checks the arithmetic. If it doesn't add up, stop before touching Fakturama.
3. Microsoft UI Automation (UIA) finds the controls. Real mouse and keyboard input operates them.
4. Every write is read back and compared. A mismatch stops the run.
5. A background thread watches for popups. It only reports them; the main thread decides.

No LLM is used while driving the UI.

## 2. How Fakturama behaves

Everything here was seen in the running app.

**Tables**

| Behaviour | What the code must do |
|---|---|
| Tables are custom-painted (NatTable), so UIA sees a blank pane | Select all rows, press Ctrl+C and read the tab-separated text. This includes rows scrolled out of view |
| Ctrl+C on an empty table opens an "Internal Error" popup | Check that a row exists before copying |
| Down on the last row wraps to the first, and identical lines copy as identical text | Never read a table row by row |
| Clicking the `Pos.` column leaves focus in the price dropdown, so the next keys change Net to `---` | Check which control has focus before sending keys |
| Search matches parts of words, each word separately: `Tax ree` finds "Tax-free" | Compare exact cell values, never the number of results |
| The list updates 47-75 ms after typing | Never trust a read made right after typing |
| Two quick clicks on a row open the record (500 ms limit) | Wait 0.6 s before clicking the same spot again |
| In the item table, Tab through Description opens a popup | Move with the arrow keys |
| A click or a new line opens a cell editor a moment later, and a key pressed too early gets lost | Wait for the editor, press Escape, then check that every cell and line was copied. Try up to 3 times |
| A picked product's price comes from its rounded gross price: it can show `19.99` and be 19.9916 | Always type the unit price |
| **The product selector closes by itself as soon as a search leaves one result.** Searching `MAT-DESK-0` added `MAT-DESK-02`, and keys typed after that go into the Quantity cell | Never type in its search box. Copy the full list and pick the row by position. The address selector doesn't do this |
| Copied cells differ from the screen: empty is `null`, price is `USD 250` or `47.599999999999994`, date is `Tue Jul 14 00:00:00 GMT+02:00 2026`, VAT is a long text with `code: [S]` and `name: [VAT 19%]` | Parse them; round prices to 2 places |
| State copies as a code: `COMMAND_ORDER_PENDING` is open, `COMMAND_CHECKED` is paid | Compare the codes |

**Fields**

| Behaviour | What the code must do |
|---|---|
| Setting Date through UIA looks right, then goes back to today | Type the digits (`07142026`), leave the field, then read back |
| Clicking the middle of a date field starts at the day, so `07142026` became Dec 7, 1420 | Click the left end of the field (the month), then type |
| Typing in a dropdown can choose the wrong option: "Credit transfer" chose "Standing agreement" | Open the list and click the option |
| Payment and VAT dropdowns show the **Description**, not the Name: "Pay Cash" for Cash | Read the Description from the list and pick that |
| **A new payment method doesn't appear in a Debtor tab that is already open** | Create the method before opening New Contact |
| The payment code's label is `!editorPaymentPaymentcode!` | Look for that text |
| The VAT list has no column for the VAT code | Open the record to check for `S` |
| Setting Net through UIA shows `Net`, but the Order stays in Gross mode | Pick it with the mouse; confirm the label says `Total Net` |
| A discount typed as `10` is stored as `-10%` and copied as `-0.1` | Compare the absolute value |
| Amounts show `$100.00` normally and `100` while focused | Compare numbers, never text |
| Fakturama rounds half up: 2.185 becomes 2.19 | Use `ROUND_HALF_UP` to 2 places |
| In a Net order, the shipping amount is net, and gets the average VAT of the lines. `Total Net` stays the sum of the lines | Compare `Total Net` with the lines, and check VAT and Total |
| The order's Discount field keeps 3 decimals (`8.7719` becomes 8.771) but shows only 5 characters (`-10.25%` as `-10.2`), and typing over another discount can leave a digit behind | Type it only over `0%`. The totals prove the rest |
| The shipping name is free text | Type "Shipping costs", so the Invoice doesn't say "Free of shipping costs" |
| **The follow-up Invoice drops the shipping** | Type it again before ticking paid |
| Total = net + VAT rounded per rate + shipping VAT rounded apart | Accept 1 cent of difference with a warning |
| Ticking **paid** creates two fields: date (today) and Value (full total) | Tick first, then set the date and check Value |
| A new Debtor's country is United States | Always set Country |
| Payment is a dropdown inside **Miscellaneous**, not its own tab | Look for it there |
| An e-mail with an unknown ending, such as `.test`, is dropped on Save without a message | Enter it as given, read it again after Save, log a warning |
| Some dropdown texts end with a space (`Credit transfer `) | Ignore spaces at the ends |

**Windows and navigation**

| Behaviour | What the code must do |
|---|---|
| An unsaved tab shows `*` in its title. After Save the `*` goes and the tab takes the record's name | Use `*` disappearing as the sign that Save finished |
| **Saving a new Order fails when the "Delivery addr." tab is in front** (2 of 2 times; with "Invoice addr." in front it saves). There is no popup, only an "Error" panel at the bottom left | Go back to "Invoice addr." before every Save. If `*` stays, read the Error panel and stop |
| The small "address type" popup has the same window class as an error (`#32770`) and an empty title | Open it inside `expect("")`; close it by clicking another field |
| The icons beside **Addresses** and **Items** have no name, only a tooltip: "Pick an address from the list of all contacts", "Pick an item from the list of all products" | Choose icons by tooltip. This also avoids the green `+` |
| Two buttons create invoices: "Create: New Invoice" in the toolbar, and "Invoice" in the Order's "Create a follow-up document" group | Search only inside that group. The button is greyed out until the Order is saved |
| Documents opens filtered to "Invoices/unpaid" as soon as any invoice exists, so Orders are hidden and the list can look empty | Always read it through `documents()` |
| The first entry of its tree shows everything only while it reads `---`. With a row selected it reads "This transaction" and shows only that one | Click "Orders" or "Invoices" instead |
| The Order's address box uses a fixed format, never shows the additional name, and hides the country for US addresses | Compare single parts (`missing_parts`) |
| The links "New product" and "New Contact" fail with an error after a customer was picked in an Order | Use the green `+` of the list |
| A tab shows `&` as `&&` | Replace it before comparing |
| A second Fakturama hangs on "No connection to the database" | Attach to the running one |
| A small window hides part of the item table | Maximise at the start |

A fresh database has only the payment method "Cash" and a 0% VAT, so the sample needs Bank Transfer and VAT 19% created.

## 3. Files and setup

```
main.py            the workflow
extract.py         data model, LLM calls, cache, checks, review file
ui.py              find, click, type, read tables
guard.py           popup guard
runlog.py          log file, run folder, the Stop error
database.py        starts Fakturama with an empty database (--new-database)
tests/             offline tests
samples/           order.png and order-shipping.png with their cached answers, and order.json checked by hand
docs/              Design.md, PLAN.md, screenshots
README.md  pyproject.toml  uv.lock  .gitignore
runs/              logs, screenshots, review files (not committed)
keys.txt           Gemini API keys (not committed)
```

- **Packages:** `uiautomation`, `google-genai` 3.12.0 (the project uses Python 3.12), `pydantic`, `pillow`, `psutil`, and `pytest` for the tests. Installed with `uv sync`.
- **Sample image:** take it from the PDF (1489x2048). The copy in the `.md` is too small to read.
- **API keys:** from `keys.txt` or the `GEMINI_API_KEY` environment variable only. Never in code, logs or the README.

```powershell
uv run main.py samples/order.png                        # continue on the current database
uv run main.py samples/order.png --new-database         # move the old database aside, start empty
uv run main.py samples/order.png --fresh                # ignore the cached answer
uv run main.py samples/order.png --debug                # also log every click, key and table read
uv run main.py --from-json runs/<time>/review.json      # continue from a corrected file
```

## 4. extract.py

### Data model

One Pydantic model with:

- **Order:** reference, date, currency
- **Debtor:** company, salutation, first name, last name, alias, email, phone
- **Billing and delivery address:** additional name, address specification, street, district, ZIP, city, country
- **Payment:** method, status, date
- **Items:** SKU, description, quantity, unit net price, VAT, discount, line total
- **Shipping** (net) and **order discount** (percent, amount, or both), if printed
- **Totals**

Every field is required. Those that may be missing also allow `null`.

Numbers are cleaned before Pydantic converts them. Money keeps its sign, so credit notes are noticed. A discount drops it, because `10%` and `-10%` mean the same there.

```python
def number(text):                                   # refuses anything unclear, never guesses
    s = str(text).replace("−", "-").strip()
    # drop a currency or % at either end only, never in the middle
    s = re.sub(r"^(-?)\s*(?:[A-Z]{3}|[€$£])?\s*|\s*(?:[A-Z]{3}|[€$£%])$", r"\1", s)
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s):
        s = s.replace(",", "")                      # 1,250.00 becomes 1250.00
    if not re.fullmatch(r"-?\d+(\.\d+)?", s):
        raise ValueError(f"unclear number: {text!r}")
    return s

TEXT = WithJsonSchema({"type": "string"})           # Gemini returns text, so nothing is rounded
Money = Annotated[Decimal, BeforeValidator(number), TEXT]
Discount = Annotated[Decimal, Field(ge=0, le=100),
                     BeforeValidator(lambda v: number(v).lstrip("-")), TEXT]
```

`TEXT` tells the model to send amounts as text. Without it, Pydantic also allows JSON numbers, which can be rounded.

### Prompt rules

- Copy text exactly. Use null when something isn't printed. Never guess.
- Write the country as its usual English name ("Germany"), to match Fakturama's list.
- Write numbers with a dot for decimals, no thousands separator, and no currency or % sign. Keep a minus. So `1.250,00 €` becomes `1250.00`.

After the call, collapse line breaks and repeated spaces. A line break would commit a table cell too early.

### Calling the models

```python
MODELS = {"gemini-helium": "high", "gemini-4-hydrogen": "ultra_high"}   # model: image detail

def send(key, seconds, model, detail, problem):
    client = genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=int(seconds * 1000),
        retry_options=types.HttpRetryOptions(attempts=1)))      # SDK retries off: ask() decides
    return client.interactions.create(
        model=model,
        input=[
            {"type": "text", "text": PROMPT + problem},     # Google advises text before a single image
            {"type": "image", "data": image_b64, "mime_type": mime, "resolution": detail},
        ],
        response_format={"type": "text", "mime_type": "application/json",
                         "schema": Order.model_json_schema()},
        store=False,                                # don't keep customer data on Google's side
    )

def extract():
    keys, left = deque(load_keys().items()), dict(MODELS)
    end = time.monotonic() + TOTAL
    text = problem = ""
    while left:                                     # each model may give one answer
        try:
            model, r = ask(keys, left, problem, end)
        except Stop as e:
            problem += f"\n{e}"                     # nobody answered
            break
        del left[model]
        text = r.output_text
        try:
            if r.status != "completed":
                raise ValueError(f"the answer is {r.status}")
            return check(Order.model_validate_json(text))
        except Exception as e:
            log(f"{model}: {e}")
            problem = f"\nThe last answer was refused: {e}"
    hand_over(text, problem)                        # writes the review file, then stops
```

- `gemini-helium` goes first. If its answer fails a check, `gemini-4-hydrogen` gets one try at higher detail. It receives everything again (image, prompt and the error), because `store=False` means Google remembers nothing.
- Keep the default thinking level and output limit. Don't send `temperature`; the model ignores it.
- Google may use free-tier data to improve its products. That's fine for the made-up sample, not for real customers.

### When a model doesn't answer

1. First model: up to 3 keys, one after the other.
2. Second model: up to 3 keys.
3. Wait 2 s and go round again, then 4 s, then 8 s.
4. After 4 rounds or 3 minutes, write the review file and stop.

```python
KEY = re.compile(r"(?<![\w-])(?:AIza[\w-]{35}|AQ\.[\w-]{20,})(?![\w-])")

def log(text):                                      # everything printed or saved goes through here
    write(re.sub(r"AIza[\w-]+|AQ\.[\w-]+", "[key]", str(text)))

def load_keys():                                    # {key: line number}, in any layout
    file = Path(__file__).with_name("keys.txt")     # found from any folder
    saved = file.read_text("utf-8", "ignore") if file.exists() else ""
    for text in (saved, os.environ.get("GEMINI_API_KEY", "")):
        keys = {}
        for row, line in enumerate(text.splitlines(), 1):
            for key in KEY.findall(line.split("#")[0]):     # "#" switches a key off
                keys.setdefault(key, row)           # a repeated key counts once
        if keys:
            return keys                             # the variable is used only if the file has no key
    return {}

KEYS_PER_MODEL, COOL_DOWNS = 3, (2, 4, 8)           # keys per round; seconds between rounds
ONE_CALL, TOTAL = 90, 180                           # longest wait, in seconds

def ask(keys, models, problem, end):                # returns (model, answer)
    for pause in (*COOL_DOWNS, 0):
        for model, detail in models.items():
            tries = 0
            while tries < min(KEYS_PER_MODEL, len(keys)):
                left = end - time.monotonic()
                if left < 5:
                    stop("no answer in time")
                key, row = keys[0]
                try:
                    return model, send(key, min(left, ONE_CALL), model, detail, problem)
                except Exception as e:
                    code = getattr(e, "status_code", 0)         # None means no reply at all
                    log(f"{model}, key on line {row}: {code} {e}")
                    if code in (404, 429):
                        break                       # model missing or limit reached: next model
                    if code in (400, 401, 403) and "api key" in str(e).lower().replace("_", " "):
                        keys.popleft()              # refused key: drop it for this run
                    elif code is None or code == 408 or code >= 500:
                        keys.rotate(-1)             # no answer: next key
                        tries += 1
                    else:
                        stop(f"the request failed ({type(e).__name__} {code}), see the log")
        if not keys:
            stop("no usable API key, see the log and the README")
        time.sleep(pause)
    stop("no model answered")
```

| Problem | What happens |
|---|---|
| No answer: busy server (408, 5xx), timeout, no internet | Next key, then the other model, then wait |
| Key refused | Dropped for this run. It doesn't count as one of the 3 tries |
| Limit reached (429) or model not found (404) | Other model, same key. If both are at their limit, wait |
| Google blocked the key's project (403) | Stop. The log names the line in `keys.txt`; put `#` in front of it |
| Any other error | Stop. It's a bug, and more keys would hide it |

- **Only 3 keys per model:** when Google is busy, other keys rarely help.
- **A limit error never moves to another key.** Each model has its own limit, so changing the model helps. Changing keys to get past a limit breaks Google's terms.
- **The SDK's own retries are off,** because they would repeat the same key.
- **Time limits:** a real call took 21 to 32 seconds, so 90 is enough.
- `main.py` catches any crash and sends it through `log()`, so a key can't leak in an error message.

### Checks

`check()` uses `Decimal`, rounded half up to 2 places:

- at least one item; reference, SKUs, descriptions, ZIP, city, payment method, and company or last name are filled in
- quantity above 0, price 0 or more, discount 0 to 100
- VAT above 0%, because the brief requires code `S` (Standard rate)
- quantity x unit price x (1 - discount/100) = line total
- net = lines - order discount + shipping, and net + VAT = gross. The printed net total may stand before or after the discount and the shipping
- the VAT total matches when rounded per rate, per line **or** once at the end. The discount and the shipping are shared between the VAT rates by the value of the lines
- dates are valid, and PAID has a payment date
- the order discount has at most 3 decimals, and its percent and amount agree. If only the amount is printed, the percent is calculated and must give that amount back within 1 cent. The other sums use the printed amount

Arithmetic proves numbers, not text. A misread name or SKU would pass, so the run prints the extracted data first.

### Review file and cache

- **Review file:** if both answers fail or nobody answers, write `runs/<time>/review.json` with the last answer (or an empty form), print the failed checks and the path, and stop. `--from-json` runs the same checks on the corrected file.
- **Cache:** the key is a hash of the image, model names, prompt and schema. Save only answers that passed, and check them again when loading. Log when the cache is used.
- **Files:** find `keys.txt`, `runs/` and the cache from the script's own folder. Read and write UTF-8.
- **Images:** send PNG, JPEG, WEBP and HEIC unchanged. Refuse other types with a clear message.

## 5. ui.py

| Function | What it does |
|---|---|
| `field(label)` | Finds a control by its UIA name inside the active tab, never from the desktop. First/last name and ZIP/city have no names, so it finds them beside their label |
| `click(control)` | Real click in the middle of the control. Waits 0.6 s before clicking the same spot again |
| `set_date(label, date)` | Clicks the left end of the field, types the digits, leaves it, reads back |
| `save()` | Brings "Invoice addr." to the front on an Order or Invoice, clicks Save once and waits for `*` to clear. If it stays, reads the Error panel and stops |
| `new_record(list, tab)` | Clicks the green `+` of a list and waits for the new tab |
| `icon(label, tooltip)` | Hovers each unnamed picture under the label and returns the one with this tooltip. Fakturama must be in front |
| `focused_in(control)` | True if the focused window handle is the control or a child of it |
| `type_text(text)` | Sends characters one by one with `SendUnicodeChar`. `SendKeys` would treat `{` and `}` as commands |
| `set_text(label, value)` | Click, check focus, select all, type, leave the field, read back and compare |
| `pick(label, option)` | Opens the list, clicks the option, then reads back. Never types |
| `search(table, text)` | Not for the product selector. Ctrl+A, type the text (or Backspace to clear), then read the search box back |
| `read_rows(table)` | See below |
| `wait(condition, timeout)` | Polls until true and checks the guard each time. No fixed sleeps. Lower the library's search timeout from 10 s to 1 s |
| `expect(title)` | A `with` block around a popup opened on purpose. Waits up to 5 s for it to close |

### Reading a table: `read_rows(table)`

1. Check a strip across the first row, 22 to 37 px below the table's top, leaving out 6 px on the left and 20 px on the right. Multiply these sizes by `GetDpiForWindow / 96`. If no pixel is darker than 128, the table is empty: return no rows and don't press Ctrl+C. This needs Fakturama's light theme.
2. Click a text cell in the first row and check `focused_in(table)`. In the item table only, press Escape to leave the cell editor. In a popup, Escape would close it.
3. Ctrl+A, note the clipboard sequence number, Ctrl+C, wait for the number to change, read the text.
4. If the number didn't change, the text is empty or the column count is wrong, stop. Never treat it as "no rows".
5. After a search, accept the result only when two reads at least 1 second apart agree. Reading "no rows" too early would create a duplicate.

### Popup guard

```python
class Guard(threading.Thread):                 # daemon thread; detects only, never clicks
    def run(self):
        try:
            while not self.stop.wait(0.2):
                self.scan()
        except Exception as e:
            self.error = e                     # a dead guard must stop the run

    def scan(self):
        with self.lock:                        # both threads call this
            now = set(dialogs_of(self.pid))    # Win32 only, see below
            self.seen &= now
            for hwnd in now - self.seen:
                name, body = title(hwnd), texts(hwnd)
                if name != self.expected and is_open(hwnd):   # not one that just closed
                    self.seen.add(hwnd)
                    self.alerts.append((hwnd, name, body))

    def check(self):                           # main thread, before AND after each action
        if self.error or not self.is_alive():
            stop("the popup guard is not running")
        self.scan()                            # catches a popup younger than 0.2 s
        while self.alerts:
            handle_or_stop(self.alerts.popleft())
        if not foreground_is_fakturama():      # same process, so our own popups count
            bring_back_or_stop()               # stops the fourth time

@contextmanager
def expect(name):                              # wraps a popup we open on purpose
    guard.expected = name
    try:
        yield
        wait(lambda: not popup_open(name), 5)  # skipped if the block above failed
    finally:
        guard.expected = None
```

`main.py` starts the guard and stops it in `try/finally`. That cleanup may only log, take a screenshot and stop the guard. It must not call `wait()` or `check()`, because the open popup would then replace the real error.

- `dialogs_of` returns Fakturama's visible `#32770` windows, plus any other window with a title bar that isn't the main window. Test for both title-bar style bits, because an open dropdown has one of them.
- `title()` uses `GetWindowTextW`. `texts()` uses `SendMessageTimeoutW` with `WM_GETTEXT`, `SMTO_ABORTIFHUNG` and 200 ms, because `GetWindowTextW` reads Fakturama's error text as empty.

| Popup | Action |
|---|---|
| Opened on purpose | Continue |
| "address type" (empty title) | Expected: `expect("")` |
| "Net values are used!" | Click OK on that window and wait up to 5 s for it to close, in a plain loop on `is_open(hwnd)`. `wait()` would call `check()` again |
| Duplicate contact or product, different address, document number exists | Screenshot, stop |
| "Save Parts" | Screenshot, stop. Its default button is OK, which would save unwanted data |
| "Internal Error" or anything unknown | Screenshot, log its text, stop |
| Another app in front | If it is still there after 0.4 s, minimize the other windows, press an unused key (Windows refuses the switch without input), bring Fakturama back, else stop. Stop the fourth time: someone is using the computer |

## 6. main.py

The Order opens first and stays open while missing records are created (step 1.8 of the brief).

| Function | Brief | Must be true before moving on |
|---|---|---|
| `preflight()` | - | One Fakturama, maximised, no popup, no `*` tabs, Cust.Ref. not in the full Documents list |
| `open_order()` | 1.3-1.8 | Date, Cust.Ref., `With VAT` and `Total Net` read back |
| `resolve_debtor()`, `select_debtor()`, `create_debtor()` | 2.1-2.13 | Company, first name, name, ZIP and city are equal. The Order's address boxes contain the right billing and delivery parts. A new Debtor's additional name is read back before Save |
| `find_payment()`, `create_payment()` | 2.10 | One exact row with the right payment code. Runs **before the New Debtor tab opens**, not during it as the brief says, because an open Debtor tab never shows the new method |
| `ensure_vat()` | 3.4-3.6 | Name, value and code `S` match. Runs only when a product must be created, before New product opens |
| `add_items()`, `select_product()` | 3.2-3.12 | Reads the full product list without searching. One row whose Item No. equals the SKU, picked by position. The new Order line then has that SKU. A product with another price or name is reused, and the other name is logged |
| `fill_line()` | 3.13-3.16 | The copied row matches quantity, price, VAT, discount and line total |
| `save_order()` | 4.1-4.5 | Just before Save, header, addresses, lines, order discount, shipping and totals are read again. After Save, `*` is gone and Documents has one row with this number, date, Cust.Ref., open state and total |
| `make_invoice()` | 4.6-5.4 | Cust.Ref., addresses, Order Date, `With VAT`, lines, totals and payment method match. If PAID, the date is right and Value equals the total. Everything is read again just before Save |
| `verify()` | 5.5-5.7 | The Invoice has the expected state and total. The Order is still open with the same reference and total |

**Rules for every step**

- **Searching:** count only rows whose key cells are exactly equal. 0 = create, 1 = use it, more than 1 or a conflict = stop.
- **Saving:** always through `save()`. If the result is unclear, look the record up. Never click Save again blindly.
- **`documents(kind)`** is the only way to read that list. It opens Data > Documents, clears the search box, clicks "Orders" or "Invoices" in the tree (missing while no such document exists) and checks the filter label.
- **`verify()`** finds the Order and the Invoice by document number, because they share a Cust.Ref.

**Filling line k:** wait for the Quantity cell that Fakturama opens, then type the unit price. Read the line, type quantity and discount only where they are wrong, and read again, up to 3 times. The table must have k rows and row k must match the image. A VAT rate that differs from the product's stops the run.

### Values for new records

| Record | Set | Leave as it is |
|---|---|---|
| Debtor | Company, First Name, Last Name. Main address: street, ZIP, city, country, e-mail, telephone, role **Invoice address** (plus **Delivery address** if identical or not printed). Miscellaneous: alias, discount 0%, Net, payment method. If printed: salutation, additional name, address specification, district | Customer ID, Salutation `---` when none is printed |
| Second address, if delivery differs | Press `+` for "additional address #1": additional name, street, ZIP, city, country, role **Delivery address** | The rest |
| Payment method | Name and Description = the method. Code: Bank Transfer = Credit transfer, Credit Card = Credit card, SEPA Direct Debit = SEPA direct debit. Cash discount, Discount Days and Net Days = 0 | Account, the three texts, **Set as standard** |
| VAT | Name and Description = `VAT 19%`, Value 19%, code `S (Standard rate)` | Standard VAT |
| Product | Item Number = SKU. Name and Description = the description. Price (gross) = unit net x (1 + VAT/100), without the line discount. Cost price 0.00, the VAT, Stock 0.00 | Category, GTIN, supplier code, allowance, picture, user field |
| Order | Date, Cust.Ref., Net. If printed: order discount, shipping text and amount | No., With VAT. If not printed: discount 0%, free shipping |
| Invoice | Payment method. If PAID: paid, date, Value | Invoice No., Invoice Date, Service date |

Build the VAT name with `f"VAT {rate.normalize():f}%"`. Without `:f`, 20% becomes `VAT 2E+1%`.

### Comparing addresses

```python
def missing_parts(shown, parts):
    shown = " ".join(shown.split())
    return [part for part in parts
            if part and not re.search(rf"(?<!\w){re.escape(part)}(?!\w)", shown)]
```

- **Billing:** company (or last name), street, ZIP, city, country.
- **Delivery:** street, ZIP, city, country. The delivery name goes into *additional name*, which this box never shows. It is checked only when the customer is created.
- **United States:** leave the country out, because Fakturama hides it.

## 7. Edge cases

| Case | What happens |
|---|---|
| Same order run twice | `preflight()` finds the Cust.Ref. and stops |
| Run stops halfway | Saved records are reused next time. The unsaved Order must be closed by hand |
| Known customer with a new delivery address | Stop. Changing a customer's record is a business decision |
| Customer with two addresses | Listed once, as BILLING. If there is still more than one exact row, stop |
| SKU `100` when only `1001` exists | A search would add `1001`. The full list is compared exactly instead, so `100` is created |
| Same SKU on two lines | One product record. Each line gets its own price, and lines are compared by position |
| Image shows a customer number | Ignored. The brief says to keep Fakturama's proposed ID |
| Image is in EUR, Fakturama shows `$` | The symbol comes from Windows' region. Compare numbers and note it in the README |
| Day-first region could swap `03/07` | The field shows the month by name, so the read-back catches it |
| VAT or Total differs from the image by a cent | Accepted with a warning, because Fakturama rounds differently. 2 cents stop the run |
| Not PAID | Leave "paid" clear, with no date or value |
| Credit note | Refused, because prices must be 0 or more |
| Existing payment method outside the mapping, such as Cash | Used as it is. Stop only if it would have to be created |
| Several VAT rates | One VAT record per rate |
| Someone uses the mouse or keyboard | Not supported. The focus and read-back checks stop the run instead of saving wrong data |
| Someone left a category selected in the VAT or payment list | Not detected. A hidden record would look missing |
| Clipboard locked by another program | Treated as a failed read, so the run stops |
| Clipboard contents are overwritten | Accepted; note it in the README |
| Display scaling | Import `uiautomation` first, because it turns on DPI awareness. Only 125% has been tested |

## 8. Build order

Each step ends in something that runs.

**Clean database:** run with `--new-database`. It moves the current database aside, and Fakturama creates an empty one. The next Order is then PO000001 again.

1. **Setup.** Git repo, with `keys.txt` and `runs/` in `.gitignore` before the first commit. Add the sample image. Commit Design.md before any code.
2. **Extraction and offline tests**, then one real call on the sample, compared field by field. Test:
   - numbers: `-10%`, `1,250.00`, `12,50`, `100USD200`
   - sums: a wrong total, and `3 x 19.99 - 10% = 53.97`
   - refused orders: no items, blank reference, 0% VAT, negative shipping, credit note
   - copied cells: `null`, `USD 250`, `47.599999999999994`, the date and VAT texts, the state codes
   - address matching, key handling, the second model, and a review file with a wrong correction
3. **`ui.py` and guard.** Test an empty table, wrong focus, two searches in a row, an error inside `expect`, and returning from another app.
4. **Order header, VAT and products.** The hardest UI, and the most value.
5. **Debtor with both addresses, and payment method.**
6. **Save the Order, create the Invoice, verify.**
7. **Full test on a clean database.** Then a second order for the same customer, a duplicate order, and a new order the prompt wasn't built on: at least 3 lines, with and without discounts, `{ }` and `( )` in a product name, and identical addresses.
8. **README, screenshots and the written question.** Show `GEMINI_API_KEY` as the normal setup and `keys.txt` as an option. List what was skipped.

## 9. Open questions

| Not confirmed yet | If it fails |
|---|---|
| How well `gemini-4-hydrogen` reads. It was busy at every try | The review file |
| Screen scaling other than 125% | A check fails and the run stops |

## 10. Not in this version

| Idea | Why not now |
|---|---|
| Resuming a run inside Fakturama | Needs to work out what was half-typed. Stopping is already safe |
| A second LLM provider | The real backup if Google is down, since both models are Google's |
| Checking SKUs and names with a second model or local OCR | The best next step for catching misread text |
| Zooming into parts of the image | Worth trying only if real orders are misread at `ultra_high` |
| An LLM deciding on unknown popups | If added, it may only choose Stop or Cancel |
| Dark theme, other languages, photographed images | Not tested |

## 11. Coverage of the brief

| Brief | Where | Status |
|---|---|---|
| Part 1, design doc | Design.md | Done |
| 1.1-1.2 extract | `extract.py` | Done |
| 1.3-1.8 open the Order | `open_order()` | Done |
| 2.1-2.13 find or create the Debtor | `resolve_debtor()` | Done. The payment method is created before the Debtor (2.10.6 differs) |
| 2.8 different delivery address | `create_debtor()` | Done, as a second address |
| 3.1-3.12 products and VAT | `add_items()`, `ensure_vat()` | Done, without searching for the SKU (3.3 differs) |
| 3.13-3.17 item lines | `fill_line()` | Done |
| 4.1, 4.3-4.5 save the Order | `save_order()` | Done |
| 4.2 order-level discount and shipping | `enter_charges()` | Done |
| 4.6-5.4 Invoice | `make_invoice()` | Done |
| 5.5-5.7 verify | `verify()` | Done |
| No hardcoded coordinates | Names, tooltips, live positions | One assumption: row height and header height in lists |
| README, screenshots, written question | README.md | Done |
