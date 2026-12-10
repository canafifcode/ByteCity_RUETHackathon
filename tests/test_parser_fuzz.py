"""Property test: render random condition trees as desk-style English; the parser must either
decline (None -> LLM fallback) or return a logically equivalent rule. A wrong parse is the only failure."""
import itertools
import json
import random

from app.parser import parse_rule

LEAVES = [
    ("the customer's SIM was swapped 60 minutes ago or less", {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}),
    ("it's a transfer to a payee they have never paid before", {"fact": "counterparty.is_new", "op": "eq", "value": True}),
    ("the amount is at least 5000 Taka", {"fact": "event.amount", "op": "gte", "value": 5000}),
    ("the amount is less than 300 Taka", {"fact": "event.amount", "op": "lt", "value": 300}),
    ("the account has already sent 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 15 minutes before this one",
     {"fact": "f.out_count_15m", "op": "gte", "value": 2}),
    ("the customer has failed to log in more than 3 times in the 30 minutes before this event", {"fact": "f.failed_logins_30m", "op": "gt", "value": 3}),
    ("the transfer was sent by RTGS", {"fact": "event.rail", "op": "eq", "value": "RTGS"}),
    ("the customer is elderly", {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}),
    ('the memo contains any of these, ignoring case: "Cash", "ঋণ"', {"fact": "event.memo", "op": "contains_any", "value": ["Cash", "ঋণ"]}),
    ("the payee has been confirmed as a fraudster", {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}),
    ("the number of different accounts that sent transfers to this same payee account in the 15 minutes before this event, this transfer included, is 3 or more",
     {"fact": "f.senders_15m", "op": "gte", "value": 3}),
    ("the same card has made 3 or more card payments of 100 Taka or less in the 10 minutes before this one", {"fact": "f.small_card_10m", "op": "gte", "value": 3}),
    ("the customer made 2 or more MFS cash-outs in the 60 minutes before this one", {"fact": "f.cash_count_60m", "op": "gte", "value": 2}),
    ("the hour on a Dhaka clock is one of 0, 1, 2 or 3", {"fact": "txn.hour", "op": "in", "value": [0, 1, 2, 3]}),
    ('the merchant\'s country is one of these: "BD", "IN"', {"fact": "event.merchant.country", "op": "in", "value": ["BD", "IN"]}),
    ('the method of the customer\'s latest password reset is something other than "SMS_OTP"', {"fact": "f.last_reset_method", "op": "neq", "value": "SMS_OTP"}),
    ("the customer's last activity before tonight was 365 days ago or more", {"fact": "event.customer.last_active_days", "op": "gte", "value": 365}),
    ("the customer's latest password reset was 20 minutes ago or less", {"fact": "f.mins_since_reset", "op": "lte", "value": 20}),
]
OUTCOMES = [
    ("decline it as an account takeover, freeze the account, and don't check any further rules", ("DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("hold it for the analysts as mule activity, and keep checking the rest", ("HOLD", "MULE_ACTIVITY", False, False)),
    ("approve it with no fraud reason and keep checking the rest", ("APPROVE", "NONE", False, False)),
]


def tree(rng, depth):
    if depth == 0 or rng.random() < 0.35:
        i = rng.randrange(len(LEAVES))
        return ("leaf", i)
    r = rng.random()
    if r < 0.2:
        return ("not", tree(rng, depth - 1))
    return (rng.choice(["all", "any"]), tree(rng, depth - 1), tree(rng, depth - 1))


def render(t, top=False):
    k = t[0]
    if k == "leaf":
        return LEAVES[t[1]][0]
    if k == "not":
        return "it is not the case that " + render(t[1])
    a, b = render(t[1]), render(t[2])
    if k == "all":
        return f"both {a} and {b}"
    return f"either {a} or {b}"


def to_cond(t):
    k = t[0]
    if k == "leaf":
        return LEAVES[t[1]][1]
    if k == "not":
        return {"not": to_cond(t[1])}
    return {k: [to_cond(t[1]), to_cond(t[2])]}


def ev(cond, assign):
    if "all" in cond:
        return all(ev(c, assign) for c in cond["all"])
    if "any" in cond:
        return any(ev(c, assign) for c in cond["any"])
    if "not" in cond:
        return not ev(cond["not"], assign)
    return assign[json.dumps(cond, sort_keys=True)]


def leaves_of(c):
    if "all" in c or "any" in c:
        return set().union(*[leaves_of(x) for x in c.get("all", c.get("any"))]) if c.get("all", c.get("any")) else set()
    if "not" in c:
        return leaves_of(c["not"])
    return {json.dumps(c, sort_keys=True)}


def equivalent(c1, c2):
    keys = sorted(leaves_of(c1) | leaves_of(c2))
    for bits in itertools.product([False, True], repeat=len(keys)):
        a = dict(zip(keys, bits))
        if ev(c1, a) != ev(c2, a):
            return False
    return True


def sentence(rng, cond_text, outcome):
    return rng.choice([f"If {cond_text}, then {outcome}.", f"{outcome[0].upper() + outcome[1:]} when {cond_text}.",
                       f"When {cond_text}, {outcome}."])


def test_random_trees_are_never_misparsed():
    rng = random.Random(7)
    parsed = declined = 0
    for _ in range(4000):
        t = tree(rng, 3)
        out_text, (dec, reason, freeze, stop) = rng.choice(OUTCOMES)
        text = sentence(rng, render(t), out_text)
        got = parse_rule(text)
        if got is None:
            declined += 1
            continue
        parsed += 1
        assert (got["decision"], got["reason"], got["freeze"], got["stop"]) == (dec, reason, freeze, stop), text
        assert equivalent(got["when"], to_cond(t)), (text, got["when"])
    print(f"parsed {parsed}, declined to LLM {declined}")
    assert parsed > 2000


def test_flat_lists_and_things_markers():
    rng = random.Random(11)
    for _ in range(600):
        idx = rng.sample(range(len(LEAVES)), rng.randint(2, 4))
        items = [LEAVES[i][0] for i in idx]
        style = rng.choice(["and", "things", "allof"])
        if style == "and":
            body = ", and ".join(items)
        elif style == "things":
            body = f"{len(items)} things come together: " + ", ".join(items[:-1]) + ", and " + items[-1]
        else:
            body = "all of these: " + "; ".join(items)
        text = f"If {body}, then decline it as an account takeover, and don't check any further rules."
        got = parse_rule(text)
        if got is None:
            continue
        expected = {"all": [LEAVES[i][1] for i in idx]}
        assert equivalent(got["when"], expected), (text, got["when"])


def test_never_invents_conditions_from_unknown_text():
    # trailing or embedded text the parser does not understand must make it decline, not drop the clause
    base = "the customer's SIM was swapped 60 minutes ago or less"
    for junk in ["and the risk score is above 80", "and the customer has a savings account", "and the merchant category is \"GROCERY\"",
                 "and the number of cards is at least 3"]:
        text = f"If {base}, {junk}, then decline it as an account takeover, and don't check any further rules."
        assert parse_rule(text) is None, text
