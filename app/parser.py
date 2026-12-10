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


# (regex, builder(match, quotes)) in priority order. All text is lower-cased except quoted values.
LEAVES = [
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
