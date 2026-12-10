"""Built-in facts and features (Rule Language §1.5, §1.6, §2).

History = every valid, non-duplicate event already processed in the night, in
seq order. Windows are [t - W minutes, t] on ts, both ends included.
"""
from datetime import date

from .validate import MONEY_OUT

MISSING = object()

OUT_TYPES = frozenset(MONEY_OUT)  # transfers, MFS cash-outs, card payments, bill payments


def path_get(obj, path: str):
    """Dotted path lookup; absent or null -> MISSING."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def same(a, b) -> bool:
    """Equal with JSON types respected (booleans are not numbers)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


def tkey(v):
    """Distinct-value key where values of different types differ."""
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    return (type(v).__name__, v)


def _amount_ge(n):
    return lambda e: _is_num(e.get("amount")) and e["amount"] >= n


def _amount_le(n):
    return lambda e: _is_num(e.get("amount")) and e["amount"] <= n


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _success(flag):
    return lambda e: e.get("success") is flag


def _new_payee(e):
    return path_get(e, "counterparty.first_seen") is MISSING


# kind: count | sum | max | distinct | last | since
# inc: the current event also counts if it qualifies
FEATURES: dict[str, dict] = {
    "f.agents_90m": dict(kind="distinct", types={"MFS_CASHOUT"}, key="account_id", win=90, inc=True, field="agent_id"),
    "f.bills_20m": dict(kind="count", types={"BILL_PAY"}, key="account_id", win=20),
    "f.card_30m": dict(kind="count", types={"CARD_TXN"}, key="card_id", win=30),
    "f.card_cnt_5m": dict(kind="count", types={"CARD_TXN"}, key="card_id", win=5),
    "f.card_count_10m": dict(kind="count", types={"CARD_TXN"}, key="card_id", win=10),
    "f.card_max_120m": dict(kind="max", types={"CARD_TXN"}, key="card_id", win=120, inc=True),
    "f.card_max_30m": dict(kind="max", types={"CARD_TXN"}, key="card_id", win=30),
    "f.card_txn_15m": dict(kind="count", types={"CARD_TXN"}, key="card_id", win=15),
    "f.cash_count_60m": dict(kind="count", types={"MFS_CASHOUT"}, key="customer.id", win=60),
    "f.cash_max_45m": dict(kind="max", types={"MFS_CASHOUT"}, key="account_id", win=45),
    "f.cashouts_10m": dict(kind="count", types={"MFS_CASHOUT"}, key="account_id", win=10),
    "f.cp_senders_30m": dict(kind="distinct", types={"TRANSFER"}, key="counterparty.account_id", win=30, inc=True, field="account_id"),
    "f.cust_amt_60m": dict(kind="sum", types={"TRANSFER", "LOGIN"}, key="customer.id", win=60),
    "f.dev_big_60m": dict(kind="count", types={"TRANSFER", "MFS_CASHOUT"}, key="device_id", win=60, filt=_amount_ge(10000)),
    "f.dev_fail_30m": dict(kind="count", types={"LOGIN"}, key="device_id", win=30, filt=_success(False)),
    "f.dev_people_60m": dict(kind="distinct", types={"LOGIN", "TRANSFER"}, key="device_id", win=60, field="customer.id"),
    "f.devices_60m": dict(kind="distinct", types={"LOGIN"}, key="customer.id", win=60, field="device_id"),
    "f.failed_25m": dict(kind="count", types={"LOGIN"}, key="customer.id", win=25, filt=_success(False)),
    "f.last_memo": dict(kind="last", types={"TRANSFER"}, key="account_id", field="memo"),
    "f.last_out_memo": dict(kind="last", types={"TRANSFER", "MFS_CASHOUT"}, key="account_id", field="memo"),
    "f.last_reset_method": dict(kind="last", types={"PASSWORD_RESET"}, key="customer.id", field="method"),
    "f.mins_since_device_change": dict(kind="since", types={"DEVICE_CHANGE"}, key="customer.id"),
    "f.mins_since_fail": dict(kind="since", types={"LOGIN"}, key="customer.id", filt=_success(False)),
    "f.mins_since_login": dict(kind="since", types={"LOGIN"}, key="customer.id", filt=_success(True)),
    "f.mins_since_out": dict(kind="since", types=OUT_TYPES, key="account_id"),
    "f.mins_since_reset": dict(kind="since", types={"PASSWORD_RESET"}, key="customer.id"),
    "f.mins_since_sim_swap": dict(kind="since", types={"SIM_SWAP"}, key="customer.id"),
    "f.new_device": dict(kind="last", types={"DEVICE_CHANGE"}, key="customer.id", field="new_device_id"),
    "f.out_cnt_60m": dict(kind="count", types=OUT_TYPES, key="account_id", win=60),
    "f.out_new_sum_90m": dict(kind="sum", types={"TRANSFER"}, key="account_id", win=90, filt=_new_payee),
    "f.out_sum_30m_inc": dict(kind="sum", types=OUT_TYPES, key="account_id", win=30, inc=True),
    "f.payers_60m": dict(kind="distinct", types={"TRANSFER"}, key="counterparty.account_id", win=60, field="account_id"),
    "f.senders_15m": dict(kind="distinct", types={"TRANSFER"}, key="counterparty.account_id", win=15, inc=True, field="account_id"),
    "f.senders_to_cp_60m": dict(kind="distinct", types={"TRANSFER"}, key="counterparty.account_id", win=60, inc=True, field="account_id"),
    "f.small_card_10m": dict(kind="count", types={"CARD_TXN"}, key="card_id", win=10, filt=_amount_le(100)),
    "f.tr_max_60m": dict(kind="max", types={"TRANSFER"}, key="account_id", win=60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = dict(kind="count", types={"LOGIN"}, key="customer.id", win=_n, filt=_success(False))
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = dict(kind="count", types=OUT_TYPES, key="account_id", win=_n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = dict(kind="sum", types=OUT_TYPES, key="account_id", win=_n)

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def is_known(name: str) -> bool:
    """A keyword of the table that is graded in `facts` (event.* is not echoed)."""
    return name in FEATURES or name in BUILTINS


def compute_feature(name: str, ev: dict, t: int, history: list) -> object:
    spec = FEATURES[name]
    kval = path_get(ev, spec["key"])
    if kval is MISSING:
        return MISSING
    types = spec["types"]
    filt = spec.get("filt")
    win = spec.get("win")
    lo = t - win * 60 if win is not None else None

    def qualifies(e, et):
        if e["type"] not in types:
            return False
        k = path_get(e, spec["key"])
        if k is MISSING or not same(k, kval):
            return False
        if filt is not None and not filt(e):
            return False
        if lo is not None and not (lo <= et <= t):
            return False
        return True

    kind = spec["kind"]
    if kind in ("last", "since"):
        for e, et in reversed(history):
            if qualifies(e, et):
                if kind == "since":
                    return (t - et) // 60
                return path_get(e, spec["field"])
        return MISSING

    items = [(e, et) for e, et in history if qualifies(e, et)]
    if spec.get("inc") and qualifies(ev, t):
        items.append((ev, t))
    if kind == "count":
        return len(items)
    if kind == "sum":
        return sum(e["amount"] for e, _ in items if _is_num(e.get("amount")))
    if kind == "max":
        vals = [e["amount"] for e, _ in items if _is_num(e.get("amount"))]
        return max(vals) if vals else MISSING
    if kind == "distinct":
        vals = {tkey(v) for v in (path_get(e, spec["field"]) for e, _ in items) if v is not MISSING}
        return len(vals)
    raise ValueError(kind)


def compute_builtin(name: str, ev: dict, t: int, night) -> object:
    typ = ev["type"]
    is_out = typ in MONEY_OUT
    if name == "account.balance":
        return night.accounts[ev["account_id"]].balance if is_out else MISSING
    if name == "txn.hour":
        return int(ev["ts"][11:13]) if is_out else MISSING
    if name == "txn.geo_is_home":
        geo = ev.get("geo")
        if not is_out or not isinstance(geo, str):
            return MISSING
        return geo == path_get(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        if not is_out:
            return MISSING
        avg = path_get(ev, "customer.avg_monthly_out")
        avg = avg if _is_num(avg) else 0
        return (ev["amount"] * 100) // max(1, avg)
    if typ != "TRANSFER":
        return MISSING
    cp = ev["counterparty"]
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        return (date.fromisoformat(ev["ts"][:10]) - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp["account_id"] in night.confirmed_fraud
    if name == "counterparty.mins_since_beneficiary_add":
        cust = path_get(ev, "customer.id")
        for e, et in reversed(night.history):
            if (e["type"] == "BENEFICIARY_ADD"
                    and same(path_get(e, "customer.id"), cust)
                    and same(path_get(e, "beneficiary.account_id"), cp["account_id"])):
                return (t - et) // 60
        return MISSING
    return MISSING


def get_fact(name: str, ev: dict, t: int, night) -> object:
    if name.startswith("event."):
        return path_get(ev, name[len("event."):])
    if name in FEATURES:
        return compute_feature(name, ev, t, night.history)
    if name in BUILTINS:
        return compute_builtin(name, ev, t, night)
    return MISSING  # anything the table does not define
