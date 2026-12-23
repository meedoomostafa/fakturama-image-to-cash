"""Turn an order image into checked data: one LLM answer, then plain arithmetic."""

import base64
import hashlib
import json
import os
import re
import time
from collections import deque
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Annotated, get_args

from google import genai
from google.genai import types
from pydantic import BaseModel, BeforeValidator, Field, WithJsonSchema

from runlog import ROOT, RUN, Stop, log, stop

MODELS = {"gemini-helium": "high", "gemini-4-hydrogen": "ultra_high"}  # model: image detail
KEYS_PER_MODEL = 3
COOL_DOWNS = (2, 4, 8)  # seconds to wait between rounds
ONE_CALL, TOTAL = 90, 180  # longest wait in seconds
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".heic": "image/heic"}

PROMPT = """Read this order image and return its data as JSON.

Text:
- Copy it exactly as printed. Never guess. Use null when something isn't printed.
- Keep the + at the start of a phone number.
- Write a country as its usual English name, for example "Germany".
- additional_name is the name printed at the top of an address, only when it differs
  from the company and from the contact person. Otherwise use null.
- delivery is null when no delivery address is printed.

Numbers:
- Use a dot for decimals, no thousands separator, no currency and no % sign.
- Keep a minus sign. "1.250,00 EUR" becomes "1250.00".
- discount is the line discount in percent. Use "0" when none is printed.
- shipping is the net shipping cost of the whole order, or null.
- order_discount is a discount on the whole order in percent, or null. A line discount
  is not an order discount.
- order_discount_amount is that same discount as an amount of money, or null.
- net_total is the printed net total or subtotal before VAT.

Dates: YYYY-MM-DD.
"""


# ---------- data model ----------

def clean(text):
    """Join lines and repeated spaces. A line break would commit a table cell too early."""
    return " ".join(text.split()) if isinstance(text, str) else text


def number(value):
    """Return a plain decimal text, or refuse it. An unclear number is never guessed."""
    text = str(value).replace("−", "-").strip()
    # A currency or % may stand at either end, but not in the middle.
    text = re.sub(r"^(-?)\s*(?:[A-Z]{3}|[€$£])?\s*|\s*(?:[A-Z]{3}|[€$£%])$", r"\1", text)
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):
        text = text.replace(",", "")
    if not re.fullmatch(r"-?\d+(\.\d+)?", text):
        raise ValueError(f"unclear number: {value!r}")
    return text


AS_TEXT = WithJsonSchema({"type": "string"})  # JSON numbers could lose digits
Text = Annotated[str, BeforeValidator(clean), Field(min_length=1)]
MaybeText = Annotated[str | None, BeforeValidator(lambda text: clean(text) or None)]
# A model sometimes puts a quote before "+49", the way spreadsheets mark text.
Phone = Annotated[str | None, BeforeValidator(lambda text: (clean(text) or "").strip("'\" ") or None)]
Number = Annotated[Decimal, BeforeValidator(number), AS_TEXT]
# "10%" and "-10%" mean the same discount.
Discount = Annotated[Decimal, Field(ge=0, le=100),
                     BeforeValidator(lambda value: number(value).lstrip("-")), AS_TEXT]


Amount = Annotated[Decimal, BeforeValidator(lambda value: number(value).lstrip("-")), AS_TEXT]


class Address(BaseModel):
    additional_name: MaybeText
    street: Text
    address_specification: MaybeText
    district: MaybeText
    zip: Text
    city: Text
    country: Text


class Debtor(BaseModel):
    company: MaybeText
    salutation: MaybeText
    first_name: MaybeText
    last_name: MaybeText
    alias: MaybeText
    email: MaybeText
    phone: Phone


class Payment(BaseModel):
    method: Text
    status: Text
    date: date | None

    @property
    def paid(self):
        return self.status.upper() == "PAID"


class Item(BaseModel):
    sku: Text
    description: Text
    quantity: Number
    unit_price: Number
    discount: Discount
    vat: Number
    line_total: Number


class Order(BaseModel):
    reference: Text
    order_date: date
    currency: MaybeText
    debtor: Debtor
    billing: Address
    delivery: Address | None
    payment: Payment
    items: list[Item]
    shipping: Number | None
    order_discount: Discount | None
    order_discount_amount: Amount | None
    net_total: Number
    vat_total: Number
    gross_total: Number

    @property
    def lines_total(self):
        return sum(item.line_total for item in self.items)

    @property
    def discount_percent(self):
        """The order discount in percent, which is what Fakturama asks for. It keeps 3 decimals."""
        if self.order_discount is None and self.order_discount_amount and self.lines_total:
            percent = self.order_discount_amount * 100 / self.lines_total
            return percent.quantize(Decimal("0.001"), ROUND_HALF_UP)
        return self.order_discount or Decimal(0)


# ---------- checks ----------

def cents(value):
    """Round like Fakturama does: half up, two places."""
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def vat_totals(items, net):
    """The ways used in practice: rounded per line, per VAT rate, or once at the end.

    net is what is left to pay before VAT. The order discount and the shipping are shared
    between the lines by their value, as Fakturama does it.
    """
    lines = sum(item.line_total for item in items)
    if not lines:
        return {Decimal(0)}
    # Divide only once, at the end, or an exact half cent could be rounded down.
    per_line = sum(cents(item.line_total * net * item.vat / (100 * lines)) for item in items)
    shares = {}
    for item in items:
        shares[item.vat] = shares.get(item.vat, 0) + item.line_total
    per_rate = sum(cents(share * net * rate / (100 * lines)) for rate, share in shares.items())
    at_end = cents(sum(item.line_total * item.vat for item in items) * net / (100 * lines))
    return {per_line, per_rate, at_end}


def check(order):
    """Return the order if everything adds up, else raise ValueError with every problem."""
    problems = []

    def require(condition, problem):
        if not condition:
            problems.append(problem)

    require(order.items, "there are no items")
    require(order.debtor.company or order.debtor.last_name, "company and last name are both missing")
    require(not order.payment.paid or order.payment.date, "the order is PAID but has no payment date")

    for item in order.items:
        require(item.quantity > 0, f"{item.sku}: quantity must be above 0")
        require(item.unit_price >= 0, f"{item.sku}: price must be 0 or more")
        require(item.vat > 0, f"{item.sku}: VAT must be above 0%")
        expected = cents(item.quantity * item.unit_price * (1 - item.discount / 100))
        require(expected == item.line_total,
                f"{item.sku}: line total is {item.line_total}, expected {expected}")

    lines, percent, shipping = order.lines_total, order.discount_percent, order.shipping or 0
    require(shipping >= 0, "shipping must be 0 or more")
    require(percent == round(percent, 3), f"the order discount of {percent}% has more than 3 decimals")
    discount, printed = lines * percent / 100, order.order_discount_amount
    if printed is not None and order.order_discount is None:
        # The percent was calculated. On a big order, 3 decimals can miss the amount.
        require(abs(cents(discount) - printed) <= Decimal("0.01"),
                f"the order discount is {printed}, but the closest Fakturama can get is {cents(discount)}")
        discount = printed
    else:
        require(printed in (None, cents(discount)),
                f"the order discount is {printed}, but {percent}% is {cents(discount)}")

    # The printed net total can stand before or after the order discount and the shipping.
    net = lines - discount + shipping
    require(order.net_total in (lines, cents(net)),
            f"net total is {order.net_total}, expected {lines} or {cents(net)}")
    vat = vat_totals(order.items, net)
    require(order.vat_total in vat, f"VAT total is {order.vat_total}, expected {vat}")
    require(cents(net) + order.vat_total == order.gross_total,
            f"gross total is {order.gross_total}, but net + VAT is {cents(net) + order.vat_total}")

    if problems:
        raise ValueError("; ".join(problems))
    return order


def read_order(text):
    return check(Order.model_validate_json(text))


# ---------- Gemini ----------

def load_keys():
    """Return {key: line number} from keys.txt, or from GEMINI_API_KEY if the file has none."""
    file = ROOT / "keys.txt"
    saved = file.read_text("utf-8", "ignore") if file.exists() else ""
    for text in (saved, os.environ.get("GEMINI_API_KEY", "")):
        keys = {}
        for row, line in enumerate(text.splitlines(), 1):
            active = line.split("#")[0]  # "#" switches a key off
            for key in re.findall(r"(?<![\w-])(?:AIza[\w-]{35}|AQ\.[\w-]{20,})(?![\w-])", active):
                keys.setdefault(key, row)
        if keys:
            return keys
    return {}


def send(key, model, prompt, image, seconds):
    """One request, without the SDK's own retries: they would repeat the same key."""
    client = genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=int(seconds * 1000),
        retry_options=types.HttpRetryOptions(attempts=1)))
    return client.interactions.create(
        model=model,
        input=[{"type": "text", "text": prompt},
               {"type": "image", "data": base64.b64encode(image.read_bytes()).decode(),
                "mime_type": IMAGE_TYPES[image.suffix.lower()], "resolution": MODELS[model]}],
        response_format={"type": "text", "mime_type": "application/json",
                         "schema": Order.model_json_schema()},
        store=False)  # don't keep customer data on Google's side


def ask(keys, models, prompt, image, deadline):
    """Return (model, answer) from the first model that answers.

    No answer: next key, then next model, then wait and start again.
    """
    for pause in (*COOL_DOWNS, 0):
        for model in models:
            tries = 0
            while tries < min(KEYS_PER_MODEL, len(keys)):
                left = deadline - time.monotonic()
                if left < 5:
                    stop("no answer in time")
                key, row = keys[0]
                try:
                    return model, send(key, model, prompt, image, min(left, ONE_CALL))
                except Exception as error:
                    code = getattr(error, "status_code", 0)  # None means no reply at all
                    log(f"{model}, key on line {row}: {code} {str(error)[:200]}")
                    if code in (404, 429):
                        # Limits are per model, so another model helps. Changing the key
                        # to get past a limit would break Google's terms.
                        break
                    if code in (400, 401, 403) and "api key" in str(error).lower().replace("_", " "):
                        keys.popleft()
                    elif code is None or code == 408 or code >= 500:
                        keys.rotate(-1)
                        tries += 1
                    else:
                        stop(f"the request failed ({type(error).__name__} {code}), see the log")
        if not keys:
            stop("no usable API key, see the README")
        time.sleep(pause)
    stop("no model answered")


def ask_gemini(image):
    """Give each model one chance to return an order that passes the checks."""
    keys, models = deque(load_keys().items()), list(MODELS)
    deadline = time.monotonic() + TOTAL
    answer = problem = ""
    while models:
        try:
            model, reply = ask(keys, models, PROMPT + problem, image, deadline)
        except Stop as error:
            problem = f"{problem}\n{error}"
            break
        models.remove(model)
        answer = reply.output_text
        try:
            if reply.status != "completed":
                raise ValueError(f"the answer is {reply.status}")
            return read_order(answer)
        except ValueError as error:
            log(f"{model}: {error}")
            problem = f"\nThe last answer was refused: {error}"
    hand_over(answer, problem)


# ---------- review file and cache ----------

def blank(model):
    """An empty form with every field, for a person to fill in."""
    form = {}
    for name, field in model.model_fields.items():
        kinds = [field.annotation, *get_args(field.annotation)]
        nested = next((k for k in kinds if isinstance(k, type) and issubclass(k, BaseModel)), None)
        form[name] = blank(nested) if nested else None
        if name == "items":
            form[name] = [form[name]]
    return form


def hand_over(answer, problem):
    """Save what we have for a person to correct, then stop."""
    try:
        form = json.loads(answer)
    except ValueError:
        form = blank(Order)
    file = RUN / "review.json"
    RUN.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(form, indent=2, ensure_ascii=False), "utf-8")
    stop(f"the image needs a manual review:{problem}\n"
         f"Correct {file} and run: uv run main.py --from-json \"{file}\"")


def extract(image, fresh=False):
    """Return the checked order from the image. A good answer is cached next to the image."""
    image = Path(image)
    if image.suffix.lower() not in IMAGE_TYPES:
        stop(f"{image.name}: use one of {', '.join(IMAGE_TYPES)}")
    if not image.exists():
        stop(f"{image} doesn't exist")

    recipe = json.dumps([MODELS, PROMPT, Order.model_json_schema()])
    fingerprint = hashlib.sha256(image.read_bytes() + recipe.encode()).hexdigest()
    cache = image.with_suffix(".cache.json")
    if cache.exists() and not fresh:
        saved = json.loads(cache.read_text("utf-8"))
        if saved["fingerprint"] == fingerprint:
            log(f"using the cached answer in {cache.name}")
            return check(Order.model_validate(saved["order"]))

    order = ask_gemini(image)
    saved = {"fingerprint": fingerprint, "order": order.model_dump(mode="json")}
    cache.write_text(json.dumps(saved, indent=2, ensure_ascii=False), "utf-8")
    return order


def from_json(file):
    """Return the order from a file corrected by hand. It gets the same checks."""
    try:
        return read_order(Path(file).read_text("utf-8-sig"))
    except (OSError, ValueError) as error:
        stop(f"{file} can't be used: {error}")
