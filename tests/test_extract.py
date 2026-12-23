"""Offline tests for the data checks and the Gemini retry rules. No key or network needed."""

import copy
import json
from types import SimpleNamespace

import pytest

import extract
import runlog
from extract import Order, check, extract as extract_image, load_keys, number
from runlog import ROOT, Stop

SAMPLE = json.loads((ROOT / "samples" / "order.json").read_text("utf-8"))


@pytest.fixture(autouse=True)
def test_run_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(runlog, "RUN", tmp_path)


def order(**changes):
    """The sample order with changes, e.g. order(items__0__sku="X")."""
    data = copy.deepcopy(SAMPLE)
    for path, value in changes.items():
        *parents, last = [int(p) if p.isdigit() else p for p in path.split("__")]
        target = data
        for parent in parents:
            target = target[parent]
        target[last] = value
    return Order.model_validate(data)


# ---------- numbers ----------

@pytest.mark.parametrize("text, expected", [
    ("250.00", "250.00"), ("1,250.00", "1250.00"), ("€ 40", "40"), ("EUR 678.30", "678.30"),
    ("19%", "19"), ("-5.00", "-5.00"), ("−5", "-5"), (3, "3"),
])
def test_clear_numbers(text, expected):
    assert number(text) == expected


@pytest.mark.parametrize("text", ["12,50", "1.250,00", "100USD200", "", "abc", "1 2", None])
def test_unclear_numbers_are_refused(text):
    with pytest.raises(ValueError):
        number(text)


# ---------- checks ----------

def test_sample_passes():
    assert str(check(order()).gross_total) == "678.30"


def test_minus_in_discount_is_ignored():
    check(order(items__0__discount="-10%"))


def test_rounds_half_up():
    # 3 x 19.99 less 10% is 53.973; 1 x 2.30 less 5% is 2.185, which must become 2.19
    items = [dict(SAMPLE["items"][0], quantity="3", unit_price="19.99", line_total="53.97"),
             dict(SAMPLE["items"][1], quantity="1", unit_price="2.30", discount="5", line_total="2.19")]
    check(order(items=items, net_total="56.16", vat_total="10.67", gross_total="66.83"))


# Every total below was read from a real Fakturama Order.
@pytest.mark.parametrize("shipping, percent, vat, gross", [
    ("10.00", None, "110.20", "690.20"),
    ("10.00", "5", "104.79", "656.29"),
    (None, "5", "102.89", "644.39"),
    ("4.99", "5.5", "103.29", "646.93"),
])
def test_shipping_and_order_discount(shipping, percent, vat, gross):
    check(order(shipping=shipping, order_discount=percent, vat_total=vat, gross_total=gross))


@pytest.mark.parametrize("shipping, percent, vat, gross", [
    ("10.00", None, "117.02", "797.02"),
    ("10.00", "5", "111.26", "757.76"),
    ("7.77", "3.33", "112.80", "768.26"),
    ("10.00", "10.25", "105.20", "716.53"),
])
def test_shipping_is_shared_between_vat_rates(shipping, percent, vat, gross):
    book = dict(SAMPLE["items"][1], sku="BOOK-7", quantity="1", unit_price="100", vat="7", line_total="100")
    check(order(items=[*SAMPLE["items"], book], shipping=shipping, order_discount=percent,
                net_total="670.00", vat_total=vat, gross_total=gross))


def test_order_discount_may_be_printed_as_an_amount():
    read = check(order(order_discount_amount="-28.50", vat_total="102.89", gross_total="644.39"))
    assert read.discount_percent == 5


@pytest.mark.parametrize("amount, vat, gross, percent", [
    ("50.00", "98.80", "618.80", "8.772"),
    ("73.03", "94.42", "591.39", "12.812"),  # 12.812% is 73.03
])
def test_an_amount_that_is_no_round_percent(amount, vat, gross, percent):
    read = check(order(order_discount_amount=amount, vat_total=vat, gross_total=gross))
    assert str(read.discount_percent) == percent


def test_an_amount_fakturama_can_not_reach_is_refused():
    # 3 decimals of a percent are steps of 1.00 here, so 12345.67 can only become 12346.00
    line = dict(SAMPLE["items"][0], quantity="400", unit_price="250", discount="0", line_total="100000.00")
    with pytest.raises(ValueError, match="closest"):
        check(order(items=[line], net_total="100000.00", order_discount_amount="12345.67",
                    vat_total="16654.32", gross_total="104308.65"))


def test_net_total_may_be_printed_after_discount_and_shipping():
    check(order(shipping="10", order_discount="5", net_total="551.50", vat_total="104.79",
                gross_total="656.29"))


@pytest.mark.parametrize("vat, gross", [("0.04", "0.24"), ("0.03", "0.23")])
def test_vat_may_be_rounded_per_line_or_per_rate(vat, gross):
    # 0.08 x 19% is 0.0152 per line (2 x 0.02 = 0.04) and 0.0304 for both (0.03)
    line = dict(SAMPLE["items"][0], quantity="1", unit_price="0.08", discount="0", line_total="0.08")
    check(order(items=[line, line], net_total="0.16", vat_total=vat,
                gross_total=str(round(0.16 + float(vat), 2))))


@pytest.mark.parametrize("changes, problem", [
    ({"net_total": "571.00"}, "net total"),
    ({"vat_total": "100.00", "gross_total": "670.00"}, "VAT total"),
    ({"gross_total": "678.31"}, "gross total"),
    ({"items__0__line_total": "451.00"}, "line total"),
    ({"items": []}, "no items"),
    ({"items__0__quantity": "0"}, "quantity"),
    ({"items__0__unit_price": "-250.00"}, "price"),
    ({"items__0__vat": "0"}, "VAT must be above"),
    ({"shipping": "10.00"}, "VAT total"),
    ({"shipping": "-10.00"}, "shipping must be"),
    ({"order_discount": "5", "order_discount_amount": "20.00"}, "order discount is 20.00"),
    ({"order_discount": "3.3333"}, "more than 3 decimals"),
    ({"payment__date": None}, "payment date"),
    ({"debtor__company": None, "debtor__last_name": None}, "both missing"),
])
def test_wrong_orders_are_refused(changes, problem):
    with pytest.raises(ValueError, match=problem):
        check(order(**changes))


@pytest.mark.parametrize("field", ["reference", "billing__zip", "items__0__sku", "payment__method"])
def test_required_text_can_not_be_blank(field):
    with pytest.raises(ValueError):
        order(**{field: "  "})


def test_line_breaks_are_removed():
    assert order(items__0__description="Desk\n  Chair").items[0].description == "Desk Chair"


def test_stray_quote_before_phone_is_removed():
    assert order(debtor__phone="'+49 30 5550 1420").debtor.phone == "+49 30 5550 1420"


# ---------- Gemini retries ----------

class ApiError(Exception):
    def __init__(self, code, text=""):
        super().__init__(text)
        self.status_code = code


BUSY, LIMIT, SILENT = ApiError(503), ApiError(429), ApiError(None)
REFUSED = ApiError(400, "API key not valid")
GOOD = SimpleNamespace(status="completed", output_text=json.dumps(SAMPLE))
WRONG = SimpleNamespace(status="completed", output_text=json.dumps(dict(SAMPLE, net_total="1")))


@pytest.fixture
def gemini(monkeypatch, tmp_path):
    """Replace the network: answers are used one by one, and every call is recorded."""
    calls, answers = [], []

    def fake_send(key, model, prompt, image, seconds):
        calls.append((model, key))
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(extract, "send", fake_send)
    monkeypatch.setattr(extract, "load_keys", lambda: {"k1": 1, "k2": 2, "k3": 3, "k4": 4})
    monkeypatch.setattr(extract.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(extract, "RUN", tmp_path / "run")
    image = tmp_path / "order.png"
    image.write_bytes(b"image")
    return SimpleNamespace(calls=calls, answers=answers, image=image, run=tmp_path / "run")


FIRST, SECOND = extract.MODELS


def test_good_answer_is_cached(gemini):
    gemini.answers.append(GOOD)
    extract_image(gemini.image)
    extract_image(gemini.image)
    assert gemini.calls == [(FIRST, "k1")]
    extract_image(gemini.image, fresh=True)
    assert len(gemini.calls) == 2


def test_wrong_answer_goes_to_the_second_model(gemini):
    gemini.answers.extend([WRONG, GOOD])
    extract_image(gemini.image)
    assert gemini.calls == [(FIRST, "k1"), (SECOND, "k1")]


def test_two_wrong_answers_write_a_review_file(gemini):
    gemini.answers.append(WRONG)
    with pytest.raises(Stop, match="manual review"):
        extract_image(gemini.image)
    review = gemini.run / "review.json"
    assert json.loads(review.read_text("utf-8"))["net_total"] == "1"
    with pytest.raises(Stop, match="net total"):  # the same checks run again
        extract.from_json(review)


@pytest.mark.parametrize("error", [BUSY, SILENT])
def test_no_answer_tries_the_next_key(gemini, error):
    gemini.answers.extend([error, GOOD])
    extract_image(gemini.image)
    assert gemini.calls == [(FIRST, "k1"), (FIRST, "k2")]


def test_busy_first_model_moves_on_after_three_keys(gemini):
    gemini.answers.extend([BUSY, BUSY, BUSY, GOOD])
    extract_image(gemini.image)
    assert [model for model, _ in gemini.calls] == [FIRST] * 3 + [SECOND]


def test_limit_changes_the_model_but_never_the_key(gemini):
    gemini.answers.append(LIMIT)
    with pytest.raises(Stop):
        extract_image(gemini.image)
    assert {key for _, key in gemini.calls} == {"k1"}
    assert gemini.calls[:2] == [(FIRST, "k1"), (SECOND, "k1")]


def test_refused_key_is_dropped(gemini):
    gemini.answers.extend([REFUSED, GOOD])
    extract_image(gemini.image)
    assert gemini.calls == [(FIRST, "k1"), (FIRST, "k2")]


def test_nobody_answers_leaves_an_empty_form(gemini):
    gemini.answers.append(BUSY)
    with pytest.raises(Stop, match="no model answered"):
        extract_image(gemini.image)
    assert len(gemini.calls) == 24
    form = json.loads((gemini.run / "review.json").read_text("utf-8"))
    assert set(form) == set(Order.model_fields) and "sku" in form["items"][0]


def test_our_own_bug_is_not_retried(gemini):
    gemini.answers.append(TypeError("bug"))
    with pytest.raises(Stop):
        extract_image(gemini.image)
    assert len(gemini.calls) == 1


def test_unknown_file_type_is_refused(tmp_path):
    with pytest.raises(Stop, match="use one of"):
        extract_image(tmp_path / "order.pdf")


def test_keys_file(monkeypatch, tmp_path):
    first, second = "AIza" + "a" * 35, "AQ." + "b" * 30
    (tmp_path / "keys.txt").write_text(f"KEY={first}\n#{second}\n{first}\n", "utf-8")
    monkeypatch.setattr(extract, "ROOT", tmp_path)
    assert load_keys() == {first: 1}
    (tmp_path / "keys.txt").unlink()
    monkeypatch.setenv("GEMINI_API_KEY", second)
    assert load_keys() == {second: 1}


def test_keys_never_reach_the_log(monkeypatch, tmp_path, capsys):
    runlog.log("failed with AIza" + "x" * 35)
    assert "xxx" not in capsys.readouterr().out + (tmp_path / "run.log").read_text("utf-8")
