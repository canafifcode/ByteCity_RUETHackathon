"""The local parser must agree with the published compiled forms and defer to the LLM when unsure."""
from app import compiler
from app.parser import parse_rule


def test_parser_matches_published_night0_rules():
    for text, expected in compiler._SEED.items():
        assert parse_rule(text) == expected, text


def test_parser_variants():
    t = ('Approve it with no fraud reason and keep checking the rest when the customer is elderly and the memo '
         'contains any of these, ignoring case: "cash", "Loan".')
    got = parse_rule(t)
    assert got["decision"] == "APPROVE" and got["reason"] == "NONE" and got["stop"] is False and got["freeze"] is False
    assert got["when"] == {"all": [
        {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
        {"fact": "event.memo", "op": "contains_any", "value": ["cash", "Loan"]}]}
    t = ("If it is not the case that either the amount is at least 5000 Taka or the transfer was sent by RTGS, "
         "hold it for the analysts as mule activity, and don't check any further rules.")
    assert parse_rule(t)["when"] == {"not": {"any": [{"fact": "event.amount", "op": "gte", "value": 5000},
                                                     {"fact": "event.rail", "op": "eq", "value": "RTGS"}]}}


def test_parser_declines_what_it_does_not_understand():
    assert parse_rule("Hold it as mule activity when the risk score is above 80, and keep checking the rest.") is None
    assert parse_rule("gibberish") is None


def test_compile_text_uses_parser_without_llm(monkeypatch):
    import asyncio
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(compiler, "_cache", {})
    text = ("If the customer's SIM was swapped 30 minutes ago or less, hold it for the analysts as an account "
            "takeover, and keep checking the rest.")
    rule = asyncio.run(compiler.compile_text(text))
    assert rule["when"] == {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 30}
    assert rule["decision"] == "HOLD"


def test_windows_missing_from_the_table_become_undefined_facts():
    t = ("Decline it as an account takeover and don't check any further rules when the customer has failed to log in "
         "3 or more times in the 50 minutes before this event.")
    assert parse_rule(t)["when"] == {"fact": "undefined.failed_logins_50m", "op": "gte", "value": 3}
    t = ("Hold it for the analysts as mule activity and keep checking the rest if the account has already sent "
         "at least 2 outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 45 minutes before this one.")
    assert parse_rule(t)["when"] == {"fact": "undefined.out_count_45m", "op": "gte", "value": 2}


# ------------------------------------------------------------------ the wider set of wordings
OUT = "then decline it as an account takeover, and don't check any further rules."


def cond(text):
    got = parse_rule(f"If {text}, {OUT}")
    return None if got is None else got["when"]


def L(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


def test_parser_alone_answers_the_ten_compile_check_cases():
    import importlib.util
    import sys
    from pathlib import Path
    sys.argv = ["x"]
    spec = importlib.util.spec_from_file_location("cc", Path(__file__).resolve().parents[1] / "scripts" / "compile_check.py")
    cc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cc)
    for text, want in cc.CASES:
        got = parse_rule(text)
        assert got is not None and cc.norm(got) == cc.norm(want), text


def test_senders_to_the_same_payee_windows():
    base = "the number of different accounts that sent transfers to this same payee account in the {w} minutes before this event{inc} is 3 or more"
    inc = ", this transfer included,"
    assert cond(base.format(w=15, inc=inc)) == L("f.senders_15m", "gte", 3)
    assert cond(base.format(w=30, inc=inc)) == L("f.cp_senders_30m", "gte", 3)
    assert cond(base.format(w=60, inc=inc)) == L("f.senders_to_cp_60m", "gte", 3)
    assert cond(base.format(w=60, inc="")) == L("f.payers_60m", "gte", 3)
    assert cond(base.format(w=45, inc="")) == L("undefined.senders_45m", "gte", 3)     # window not in the table


def test_card_counts_cashouts_bills_and_sums():
    card = "the same card has made at least 2 card payments in the {w} minutes before this one"
    for w, name in [(5, "f.card_cnt_5m"), (10, "f.card_count_10m"), (15, "f.card_txn_15m"), (30, "f.card_30m")]:
        assert cond(card.format(w=w)) == L(name, "gte", 2)
    assert cond(card.format(w=20)) == L("undefined.card_count_20m", "gte", 2)
    assert cond("the same card has made 3 or more card payments of 100 Taka or less in the 10 minutes before this one") == L("f.small_card_10m", "gte", 3)
    assert cond("the account has already made 1 or more MFS cash-outs in the 10 minutes before this one") == L("f.cashouts_10m", "gte", 1)
    assert cond("the customer made 2 or more MFS cash-outs in the 10 minutes before this one") == L("undefined.cashouts_10m_customer", "gte", 2)
    assert cond("the account has already made at least 2 bill payments in the 20 minutes before this one") == L("f.bills_20m", "gte", 2)
    s = "the total of the outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the {w} minutes before this one{inc} is at least 80000 Taka"
    assert cond(s.format(w=30, inc=", this one included,")) == L("f.out_sum_30m_inc", "gte", 80000)
    assert cond(s.format(w=30, inc="")) == L("f.out_sum_30m", "gte", 80000)
    assert cond(s.format(w=90, inc="")) == L("f.out_sum_90m", "gte", 80000)
    assert cond(s.format(w=45, inc="")) == L("undefined.out_sum_45m", "gte", 80000)


def test_text_valued_facts_and_operators():
    assert cond('the merchant\'s country is one of these: "BD", "IN"') == L("event.merchant.country", "in", ["BD", "IN"])
    assert cond('the merchant\'s category is none of these: "GROCERY"') == L("event.merchant.category", "not_in", ["GROCERY"])
    assert cond('the payee\'s bank is not equal to "Eastern Bank"') == L("event.counterparty.bank", "neq", "Eastern Bank")
    assert cond('the biller category is equal to "ELECTRICITY"') == L("event.biller_category", "eq", "ELECTRICITY")
    assert cond("the memo is missing or null") == L("event.memo", "is_missing", None)
    assert cond('the memo contains any of these, ignoring case: "cash", "ঋণ"') == L("event.memo", "contains_any", ["cash", "ঋণ"])
    assert cond("the device the customer last changed to is missing or null") == L("f.new_device", "is_missing", None)


def test_hours_minutes_since_and_payee_facts():
    assert cond("the hour on a Dhaka clock is one of 0, 1, 2 or 3") == L("txn.hour", "in", [0, 1, 2, 3])
    assert cond("the hour on a Dhaka clock is none of 9, 10") == L("txn.hour", "not_in", [9, 10])
    assert cond("the hour on a Dhaka clock is at least 22") == L("txn.hour", "gte", 22)
    assert cond("the customer's latest device change was 30 minutes ago or less") == L("f.mins_since_device_change", "lte", 30)
    assert cond("the customer's latest failed login was more than 5 minutes ago") == L("f.mins_since_fail", "gt", 5)
    assert cond("the customer's latest successful login was 10 minutes ago or more") == L("f.mins_since_login", "gte", 10)
    assert cond("the account's latest outgoing payment (a transfer, MFS cash-out, card payment or bill payment) was 3 minutes ago or less") == L("f.mins_since_out", "lte", 3)
    assert cond("the customer first paid this payee 7 days ago or more") == L("counterparty.first_seen_days", "gte", 7)
    assert cond("the customer added this payee as a beneficiary 15 minutes ago or less") == L("counterparty.mins_since_beneficiary_add", "lte", 15)
    assert cond("the payee has been confirmed as a fraudster by the bank's analysts") == L("counterparty.confirmed_fraud", "eq", True)
    assert cond("the amount is 150 percent or more of their average monthly outgoing amount") is None   # not the desk's form: left to the LLM
    assert cond("the amount is more than 200 percent of their average monthly outgoing amount") == L("txn.amount_pct_of_monthly_avg", "gt", 200)
    assert cond("what the customer could still spend from the account just before this event is less than 500 Taka") == L("account.balance", "lt", 500)
    assert cond("it's a card payment") == L("event.type", "eq", "CARD_TXN")
    assert cond("it's a transfer to a payee they have never paid before") == L("counterparty.is_new", "eq", True)
    assert cond("the transfer was made from the customer's home city or district") == L("txn.geo_is_home", "eq", True)


def test_typed_comparisons_keep_the_named_type():
    assert cond("whether the payee is new equals the number 1") == L("counterparty.is_new", "eq", 1)
    assert cond("whether the payee is new equals true") == L("counterparty.is_new", "eq", True)


def test_close_but_different_wordings_are_left_to_the_llm():
    for text in [
        "the merchant's region is one of these: \"BD\"",                                        # not a table concept
        "the number of different accounts that sent transfers to this payee in the 15 minutes before this event is 3 or more",
        "the same card has made 3 or more card payments of 250 Taka or less in the 10 minutes before this one",
        "the customer's latest password reset was around 20 minutes ago",                        # vague word
        "the customer made 2 or more MFS cash-outs lately",                                      # no window
        "the hour on a Dhaka clock is between 1 and 4",                                          # 'between' is never used by the desk
        'the memo contains "cash"',
    ]:
        assert cond(text) is None, text
