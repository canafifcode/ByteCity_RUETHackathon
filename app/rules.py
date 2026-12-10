"""Compiled-rule evaluation (Rule Language §1.3, §1.4).

A compiled rule: {"id", "priority", "when": condition,
                  "decision", "reason", "freeze", "stop"}
"""
import unicodedata

from .features import MISSING, same

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def leaf(op: str, f, v) -> bool:
    if op == "is_missing":
        return f is MISSING or f is None
    if f is MISSING or f is None:
        return False
    if op == "eq":
        return same(f, v)
    if op == "neq":
        if isinstance(f, bool) != isinstance(v, bool):
            return False
        if _num(f) and _num(v):
            return f != v
        return type(f) is type(v) and f != v
    if op in ("gt", "gte", "lt", "lte"):
        if not (_num(f) and _num(v)):
            return False
        return {"gt": f > v, "gte": f >= v, "lt": f < v, "lte": f <= v}[op]
    if op == "in":
        return isinstance(v, list) and any(same(f, e) for e in v)
    if op == "not_in":
        return isinstance(v, list) and not any(same(f, e) for e in v)
    if op == "contains_any":
        if not isinstance(f, str) or not isinstance(v, list):
            return False
        fs = _norm(f)
        return any(isinstance(e, str) and _norm(e) in fs for e in v)
    return False


def evaluate(cond: dict, get) -> bool:
    if "all" in cond:
        return all(evaluate(c, get) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, get) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], get)
    return leaf(cond.get("op"), get(cond.get("fact", "")), cond.get("value"))


def facts_of(cond: dict, out: list) -> list:
    """Fact names a condition reads, in first-seen order."""
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any", [])):
            facts_of(c, out)
    elif "not" in cond:
        facts_of(cond["not"], out)
    else:
        f = cond.get("fact")
        if isinstance(f, str) and f not in out:
            out.append(f)
    return out


def check_condition(cond, depth: int = 0) -> None:
    """Shape check for a compiled condition; raises ValueError."""
    if not isinstance(cond, dict) or depth > 12:
        raise ValueError("condition must be an object")
    if "all" in cond or "any" in cond:
        kids = cond.get("all", cond.get("any"))
        if not isinstance(kids, list):
            raise ValueError("all/any must be a list")
        for c in kids:
            check_condition(c, depth + 1)
    elif "not" in cond:
        check_condition(cond["not"], depth + 1)
    else:
        if not isinstance(cond.get("fact"), str):
            raise ValueError("leaf needs a fact")
        if cond.get("op") not in OPS:
            raise ValueError(f"bad op {cond.get('op')!r}")
        if cond["op"] != "is_missing" and "value" not in cond:
            raise ValueError("leaf needs a value")


def check_compiled(rule: dict) -> None:
    check_condition(rule.get("when"))
    if rule.get("decision") not in SEVERITY:
        raise ValueError("bad decision")
    if rule.get("reason") not in REASONS:
        raise ValueError("bad reason")
    if not isinstance(rule.get("freeze", False), bool) or not isinstance(rule.get("stop"), bool):
        raise ValueError("freeze/stop must be booleans")
