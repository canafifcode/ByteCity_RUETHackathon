"""Deterministic parser for the desk's rule wording (Rule Language section 1.7).

Returns the flat compiled-rule dict used by app/compiler.py, or None when any part of the text is not understood.

It is deliberately strict: it recognises a set of leaf phrases, builds the and/or/not structure from the
connective words, and returns None (so the LLM fallback runs) as soon as any part of the text is not understood.
"""
from __future__ import annotations

import re

NUM = r"-?\d+"
_PRE = {"at least": "gte", "no more than": "lte", "more than": "gt", "less than": "lt",
        "equal to": "eq", "exactly": "eq"}
_POST = {"or more": "gte", "or less": "lte"}
CMP = (r"(?:(?P<pre>at least|no more than|more than|less than|equal to|exactly)\s+)?"
       r"(?P<n>-?\d+)(?:\s+taka)?(?:\s+(?P<post>or more|or less))?")
WIN = r"(?P<w>\d+)"
SUBJ = r"(?:the customer(?:'s)?|their|this customer(?:'s)?)?\s*"


def _op(m):
    pre, post = m.group("pre"), m.group("post")
    return _PRE[pre] if pre else (_POST[post] if post else "eq")


def _leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


SEGMENTS = {"student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS", "elderly": "ELDERLY",
            "expat family": "EXPAT_FAMILY", "general": "GENERAL"}
OUT_WINDOWS = {10, 15, 20, 25, 30}
FAIL_WINDOWS = {20, 30, 45, 60}


def _out_count(m, q=None):
    w = int(m.group("w"))
    if w == 60:
        name = "f.out_cnt_60m"
    elif w in OUT_WINDOWS:
        name = f"f.out_count_{w}m"
    else:
        name = f"undefined.out_count_{w}m"      # window not in the keyword table: reads as missing
    return _leaf(name, _op(m), int(m.group("n")))


def _failed(m, q=None):
    w = int(m.group("w"))
    if w == 25:
        name = "f.failed_25m"
    elif w in FAIL_WINDOWS:
        name = f"f.failed_logins_{w}m"
    else:
        name = f"undefined.failed_logins_{w}m"  # window not in the keyword table: reads as missing
    return _leaf(name, _op(m), int(m.group("n")))


def _quoted(chunk, quotes):
    ids = re.findall(r"§(\d+)§", chunk)
    return [quotes[int(i)] for i in ids]



# ---------------------------------------------------------------------------------------------------
# More wordings. Every pattern is anchored on a distinctive phrase of the keyword table's meaning; a
# window or amount the table does not define becomes an "undefined.<name>" fact (reads as missing).
# ---------------------------------------------------------------------------------------------------
WINB = r"in the (?P<w>\d+) minutes? before this (?:one|event|payment|transfer|cash-out|card payment)"
INC = (r"(?P<inc>,? (?:this (?:one|event|transfer|payment|cash-out|card payment) included|"
       r"including this (?:one|event|transfer|payment|cash-out|card payment)),?)?")
HOURS = r"(?P<l>-?\d+(?:(?:,\s*(?:or\s+)?|\s+or\s+)-?\d+)*)"
LISTQ = r"§\d+§(?:,? (?:or )?§\d+§)*"


def _tail(unit):
    return (r"(?:(?P<pre>at least|no more than|more than|less than|equal to|exactly)\s+)?(?P<n>-?\d+) "
            + unit + r" ago(?:\s+(?P<post>or more|or less))?")


def _num(m):
    return int(m.group("n"))


def _senders(m, q=None):
    w, inc = int(m.group("w")), bool(m.group("inc"))
    name = {(15, True): "f.senders_15m", (30, True): "f.cp_senders_30m",
            (60, True): "f.senders_to_cp_60m", (60, False): "f.payers_60m"}.get(
        (w, inc), f"undefined.senders_{w}m" + ("_inc" if inc else ""))
    return _leaf(name, _op(m), _num(m))


def _small_card(m, q=None):
    w = int(m.group("w"))
    return _leaf("f.small_card_10m" if w == 10 else f"undefined.small_card_{w}m", _op(m), _num(m))


def _card_count(m, q=None):
    w = int(m.group("w"))
    name = {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}.get(
        w, f"undefined.card_count_{w}m")
    return _leaf(name, _op(m), _num(m))


def _cashouts(m, q=None):
    w, who = int(m.group("w")), m.group("s").split()[-1]
    if who == "customer" and w == 60:
        name = "f.cash_count_60m"
    elif who == "account" and w == 10:
        name = "f.cashouts_10m"
    else:
        name = f"undefined.cashouts_{w}m_{who}"
    return _leaf(name, _op(m), _num(m))


def _bills(m, q=None):
    w = int(m.group("w"))
    return _leaf("f.bills_20m" if w == 20 else f"undefined.bills_{w}m", _op(m), _num(m))


def _out_sum(m, q=None):
    w, inc = int(m.group("w")), bool(m.group("inc"))
    name = {(30, True): "f.out_sum_30m_inc", (15, False): "f.out_sum_15m", (30, False): "f.out_sum_30m",
            (60, False): "f.out_sum_60m", (90, False): "f.out_sum_90m"}.get(
        (w, inc), f"undefined.out_sum_{w}m" + ("_inc" if inc else ""))
    return _leaf(name, _op(m), _num(m))


def _ints(chunk):
    return [int(x) for x in re.findall(r"-?\d+", chunk)]


def _mins(fact):
    return lambda m, q=None: _leaf(fact, _op(m), _num(m))


STR_SUBJECTS = [
    (r"the memo", "event.memo"),
    (r"the merchant's country", "event.merchant.country"),
    (r"the merchant's category", "event.merchant.category"),
    (r"the biller category", "event.biller_category"),
    (r"the payee's bank", "event.counterparty.bank"),
    (r"the payee's name", "event.counterparty.name"),
    (r"the method of the customer's latest password reset", "f.last_reset_method"),
    (r"the device the customer last changed to", "f.new_device"),
]
_STR_OPS = (rf"(?:is one of these: (?P<in>{LISTQ})|is none of these: (?P<notin>{LISTQ})|"
            r"is (?:not equal to|something other than) (?P<neq>§\d+§)|is equal to (?P<eq>§\d+§)|"
            rf"(?P<miss>is missing or null)|contains any of these, ignoring case: (?P<any>{LISTQ}))")


def _str_builder(fact):
    def build(m, q):
        if m.group("in") is not None:
            return _leaf(fact, "in", _quoted(m.group("in"), q))
        if m.group("notin") is not None:
            return _leaf(fact, "not_in", _quoted(m.group("notin"), q))
        if m.group("neq") is not None:
            return _leaf(fact, "neq", _quoted(m.group("neq"), q)[0])
        if m.group("eq") is not None:
            return _leaf(fact, "eq", _quoted(m.group("eq"), q)[0])
        if m.group("miss") is not None:
            return _leaf(fact, "is_missing", None)
        return _leaf(fact, "contains_any", _quoted(m.group("any"), q))
    return build


def _hour(m, q=None):
    if m.group("op") == "none of":
        return _leaf("txn.hour", "not_in", _ints(m.group("l")))
    return _leaf("txn.hour", "in", _ints(m.group("l")))


def _typed_is_new(m, q=None):
    v = m.group("v")
    if v == "true":
        value = True
    elif v == "false":
        value = False
    else:
        value = int(m.group("n"))
    return _leaf("counterparty.is_new", "eq", value)


EVENT_TYPES_SAID = {"transfer": "TRANSFER", "mfs cash-out": "MFS_CASHOUT", "card payment": "CARD_TXN",
                    "bill payment": "BILL_PAY"}

EXTRA = [
    (re.compile(r"all of an empty list of conditions are met, which is always true"), lambda m, q: {"all": []}),
    (re.compile(r"any one of an empty list of conditions is met, which is never true"), lambda m, q: {"any": []}),
    (re.compile(r"whether the payee is new (?:equals|is equal to) (?P<v>true|false|the number (?P<n>-?\d+))"),
     _typed_is_new),
    # --- different senders to the same payee
    (re.compile(r"the number of different accounts that sent transfers to (?:this|the) same payee account "
                + WINB + INC + rf" (?:is|are) {CMP}"), _senders),
    # --- card payments
    (re.compile(rf"the same card has (?:already )?made {CMP} card payments? of 100 taka or less " + WINB),
     _small_card),
    (re.compile(rf"the same card has (?:already )?made {CMP} card payments? " + WINB), _card_count),
    # --- cash-outs, bills, sums of outgoing payments
    (re.compile(rf"(?P<s>the customer|this customer|the account|this account)(?: has)?(?: already)? made {CMP} "
                r"mfs cash-outs? " + WINB), _cashouts),
    (re.compile(rf"(?:the|this) account has (?:already )?(?:paid|made) {CMP} bill payments? " + WINB), _bills),
    (re.compile(r"the total of the outgoing payments(?: \([^)]*\))? from (?:this|the) account " + WINB + INC
                + rf" (?:is|are) {CMP}"), _out_sum),
    # --- hour, activity, amounts
    (re.compile(rf"the hour (?:on|of|shown by) a dhaka clock (?:is|was) (?P<op>one of|none of) {HOURS}"), _hour),
    (re.compile(rf"the hour (?:on|of|shown by) a dhaka clock (?:is|was) {CMP}"), _mins("txn.hour")),
    (re.compile(r"the customer's last activity before tonight was " + _tail("days")),
     _mins("event.customer.last_active_days")),
    (re.compile(rf"the amount is {CMP} percent of (?:what they usually send out in a month, as a whole-number "
                r"percentage of )?(?:their|the customer's) average monthly outgoing amount"),
     _mins("txn.amount_pct_of_monthly_avg")),
    (re.compile(rf"(?:what the customer could still spend from the account just before this event|"
                rf"the account balance just before this event) is {CMP}"), _mins("account.balance")),
    # --- minutes since the latest ...
    (re.compile(r"the customer's (?:latest )?password reset (?:was|happened) " + _tail("minutes")),
     _mins("f.mins_since_reset")),
    (re.compile(r"the customer's (?:latest )?device change (?:was|happened) " + _tail("minutes")),
     _mins("f.mins_since_device_change")),
    (re.compile(r"the customer's (?:latest )?failed login (?:was|happened) " + _tail("minutes")),
     _mins("f.mins_since_fail")),
    (re.compile(r"the customer's (?:latest )?successful login (?:was|happened) " + _tail("minutes")),
     _mins("f.mins_since_login")),
    (re.compile(r"the account's (?:latest )?outgoing payment(?: \([^)]*\))? (?:was|happened) " + _tail("minutes")),
     _mins("f.mins_since_out")),
    # --- payee
    (re.compile(r"the customer first paid this payee " + _tail("days")), _mins("counterparty.first_seen_days")),
    (re.compile(r"the customer added this payee as a beneficiary " + _tail("minutes")),
     _mins("counterparty.mins_since_beneficiary_add")),
    (re.compile(r"the payee has been confirmed as a fraudster(?: by the bank's analysts)?"),
     lambda m, q: _leaf("counterparty.confirmed_fraud", "eq", True)),
    # --- where it happened, what it is
    (re.compile(r"(?:it|the transfer|the cash-out|the payment) was made (?:in|from) the customer's home "
                r"(?:city or district|city|district)"), lambda m, q: _leaf("txn.geo_is_home", "eq", True)),
    (re.compile(r"it(?:'s| is) an? (transfer|mfs cash-out|card payment|bill payment)(?! to a payee)"),
     lambda m, q: _leaf("event.type", "eq", EVENT_TYPES_SAID[m.group(1)])),
] + [(re.compile(subj + " " + _STR_OPS), _str_builder(fact)) for subj, fact in STR_SUBJECTS]

# (regex, builder(match, quotes)) in priority order. All text is lower-cased except quoted values.
LEAVES = EXTRA + [
    (re.compile(rf"{SUBJ}(?:latest )?sim (?:card )?(?:was swapped|swap was) "
                rf"(?:(?P<pre>at least|no more than|more than|less than|equal to|exactly)\s+)?"
                rf"(?P<n>-?\d+) minutes? ago(?:\s+(?P<post>or more|or less))?"),
     lambda m, q: _leaf("f.mins_since_sim_swap", _op(m), int(m.group("n")))),
    (re.compile(r"(?:it(?:'s| is) )?a transfer to a payee (?:that )?(?:they have|this customer has|the customer has) never paid before"),
     lambda m, q: _leaf("counterparty.is_new", "eq", True)),
    (re.compile(r"(?:it(?:'s| is) )?a transfer to a payee (?:that )?(?:they have|this customer has|the customer has) paid before"),
     lambda m, q: _leaf("counterparty.is_new", "eq", False)),
    (re.compile(rf"(?:this|the) account (?:has )?(?:already )?(?:sent|made) {CMP} outgoing payments?"
                rf"(?: \([^)]*\))? in the {WIN} minutes? before this (?:one|event|payment)"),
     _out_count),
    (re.compile(rf"{SUBJ}(?:has )?failed to log in {CMP} times? in the {WIN} minutes? before this (?:event|one)"),
     _failed),
    (re.compile(rf"the (?:transfer |payment )?amount is {CMP}"),
     lambda m, q: _leaf("event.amount", _op(m), int(m.group("n")))),
    (re.compile(r"the payee has been confirmed as a fraudster"),
     lambda m, q: _leaf("counterparty.confirmed_fraud", "eq", True)),
    (re.compile(r"(?:(?:the transfer|it)(?:'s| is| was)? )?(?:a transfer )?(?:was )?(?:sent|made) (?:by|over|through|via) (?:the )?(npsb|beftn|rtgs|internal)(?: rail)?"),
     lambda m, q: _leaf("event.rail", "eq", m.group(1).upper())),
    (re.compile(r"(?:the customer is|it(?:'s| is) from) (?:an? )?(student|salaried|business|elderly|expat family|general)"
                r"(?: customer)?"),
     lambda m, q: _leaf("event.customer.segment", "eq", SEGMENTS[m.group(1)])),
    (re.compile(r"(?:the customer is )?aged 60 or more"),
     lambda m, q: _leaf("event.customer.age_band", "eq", "60+")),
    (re.compile(r"the memo contains any of these, ignoring case: (?P<l>(?:§\d+§(?:,? (?:or )?)?)+)"),
     lambda m, q: _leaf("event.memo", "contains_any", _quoted(m.group("l"), q))),
    (re.compile(r"the memo is missing or null"),
     lambda m, q: _leaf("event.memo", "is_missing", None)),
]

OUTCOME_DECISION = re.compile(r"\b(approve|hold|decline) it\b(?: for the analysts)?")
OUTCOME_REASON = re.compile(
    r"(?:as an account takeover|as mule activity|as a social engineering scam|as card testing|"
    r"as a dormant reactivation|with no fraud reason)")
REASONS = {"as an account takeover": "ACCOUNT_TAKEOVER", "as mule activity": "MULE_ACTIVITY",
           "as a social engineering scam": "SOCIAL_ENGINEERING_SCAM", "as card testing": "CARD_TESTING",
           "as a dormant reactivation": "DORMANT_REACTIVATION", "with no fraud reason": "NONE"}
FREEZE = re.compile(r"(?:,? and )?freeze the account")
STOP_T = re.compile(r"(?:once that matches,? )?(?:and )?(?:don't|do not) check any further rules")
STOP_F = re.compile(r"(?:and )?keep checking the rest")

MARKERS = [
    (re.compile(r"on top of both of those"), "AND"),
    (re.compile(r"(?:(?:when|if) )?(?:two|three|four|five|\d+) things (?:come together|are true)"), "ALL"),
    (re.compile(r"all of these"), "ALL"),
    (re.compile(r"any one of these"), "ANY"),
    (re.compile(r"it is not the case that"), "NOT"),
    (re.compile(r"\beither\b"), "EITHER"),
    (re.compile(r"\bboth\b"), "BOTH"),
    (re.compile(r"\band\b"), "AND"),
    (re.compile(r"\bor\b"), "OR"),
    (re.compile(r"[,;:]"), "SEP"),
]
FILLER = re.compile(r"\b(?:if|when|then|so|once that matches)\b|[.]")


class _Fail(Exception):
    pass


def _tokenize(skel: str):
    """skel contains L<k> leaf tokens and words. Returns token list or raises _Fail."""
    toks = []
    i = 0
    skel = skel.strip()
    while i < len(skel):
        if skel[i].isspace():
            i += 1
            continue
        m = re.match(r"⟦(\d+)⟧", skel[i:])
        if m:
            toks.append(("LEAF", int(m.group(1))))
            i += m.end()
            continue
        m = FILLER.match(skel[i:])
        if m:
            i += m.end()
            continue
        for rx, kind in MARKERS:
            m = rx.match(skel[i:])
            if m:
                toks.append((kind, None))
                i += m.end()
                break
        else:
            raise _Fail(skel[i:i + 20])
    # drop leading and trailing separators / connectives left by removed outcome clauses
    while toks and toks[-1][0] in ("SEP", "AND"):
        toks.pop()
    while toks and toks[0][0] in ("SEP", "AND"):
        toks.pop(0)
    return toks


class _P:
    def __init__(self, toks, leaves):
        self.t, self.leaves, self.i = toks, leaves, 0

    def peek(self):
        return self.t[self.i][0] if self.i < len(self.t) else None

    def eat_connector(self):
        n = 0
        while self.peek() in ("SEP", "AND"):
            self.i += 1
            n += 1
        return n

    def item(self):
        k = self.peek()
        if k == "LEAF":
            v = self.leaves[self.t[self.i][1]]
            self.i += 1
            return v
        if k == "NOT":
            self.i += 1
            return {"not": self.item()}
        if k == "EITHER":
            self.i += 1
            items = [self.item()]
            while True:
                save = self.i
                while self.peek() == "SEP":
                    self.i += 1
                if self.peek() == "OR":
                    self.i += 1
                    items.append(self.item())
                else:
                    self.i = save
                    break
            if len(items) < 2:
                raise _Fail("either")
            return {"any": items}
        if k == "BOTH":
            self.i += 1
            a = self.item()
            while self.peek() == "SEP":
                self.i += 1
            if self.peek() != "AND":
                raise _Fail("both")
            self.i += 1
            return {"all": [a, self.item()]}
        if k in ("ALL", "ANY"):
            self.i += 1
            while self.peek() == "SEP":
                self.i += 1
            items = [self.item()]
            sep = "AND" if k == "ALL" else "OR"
            while self.peek() in ("SEP", sep):
                while self.peek() in ("SEP", sep):
                    self.i += 1
                items.append(self.item())
            return {"all" if k == "ALL" else "any": items}
        raise _Fail(str(k))

    def top(self):
        node = self.item()
        items = [node]
        while self.peek() in ("SEP", "AND"):
            self.eat_connector()
            items.append(self.item())
        if self.i != len(self.t):
            raise _Fail("trailing")
        return items[0] if len(items) == 1 else {"all": items}


def parse_rule(text: str):
    quotes: list = []

    def stash(m):
        quotes.append(m.group(1))
        return f"§{len(quotes) - 1}§"

    s = re.sub(r"[“”]", '"', text)
    s = re.sub(r"[‘’]", "'", s)
    s = re.sub(r'"([^"]*)"', stash, s)
    s = re.sub(r"\s+", " ", s).strip().lower()

    # --- outcome --------------------------------------------------------------------
    dm = OUTCOME_DECISION.findall(s)
    if len(dm) != 1:
        return None
    decision = dm[0].upper()
    s = OUTCOME_DECISION.sub(" ", s)
    rm = OUTCOME_REASON.findall(s)
    if len(rm) != 1:
        return None
    reason = REASONS[rm[0]]
    s = OUTCOME_REASON.sub(" ", s)
    freeze = bool(FREEZE.search(s))
    s = FREEZE.sub(" ", s)
    if freeze and decision != "DECLINE":
        return None
    st, sf = bool(STOP_T.search(s)), bool(STOP_F.search(s))
    if st == sf:
        return None
    s = STOP_T.sub(" ", STOP_F.sub(" ", s))

    # --- leaves -----------------------------------------------------------------------
    leaves: list = []
    for rx, build in LEAVES:
        while True:
            m = rx.search(s)
            if not m:
                break
            leaves.append(build(m, quotes))
            s = s[:m.start()] + f" ⟦{len(leaves) - 1}⟧ " + s[m.end():]
    if not leaves:
        return None
    # leaf tokens must be read in text order
    order = [int(x) for x in re.findall(r"⟦(\d+)⟧", s)]
    remap = {old: new for new, old in enumerate(order)}
    leaves = [leaves[o] for o in order]
    s = re.sub(r"⟦(\d+)⟧", lambda m: f"⟦{remap[int(m.group(1))]}⟧", s)

    try:
        cond = _P(_tokenize(s), leaves).top()
    except _Fail:
        return None
    return {"when": cond, "decision": decision, "reason": reason, "freeze": freeze, "stop": st}
