import asyncio
import copy
import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from app import compiler  # noqa: E402
from app.features import MISSING  # noqa: E402
from app.main import app, sessions  # noqa: E402
from app.rules import leaf  # noqa: E402
import replay  # noqa: E402

NIGHT0 = ROOT / "tests" / "nights" / "night0.json"
CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Rajshahi", "account_age_days": 100, "last_active_days": 1}
CUST2 = dict(CUST, id="C-2")


def run(coro):
    return asyncio.run(coro)


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def ts(minute: int) -> str:
    h, m = divmod(minute, 60)
    return f"2026-12-10T{22 + h:02d}:{m:02d}:00+06:00"


def rule(rid, text, compiled, priority=10, enabled=True):
    compiler._cache[text] = compiled
    return {"id": rid, "priority": priority, "enabled": enabled, "text": text}


def start(sid, rules, accounts=None, cap=5, default=None):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": ts(119), "hold_capacity_per_hour": cap,
                       "gap_timeout_ms": 300,
                       "accounts": accounts or [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000}],
                       "rules": {"version": "R", "default": default or {"decision": "APPROVE", "reason": "NONE"},
                                 "rules": rules}}}


def transfer(sid, seq, minute, amount, cp="X-9", first_seen=None, rail="NPSB", acct="A-1", cust=CUST, memo=None):
    ev = {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(minute), "received_at": ts(minute),
          "customer": cust, "account_id": acct, "amount": amount, "rail": rail, "device_id": "D-1",
          "geo": "Dhaka", "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}}
    if memo is not None:
        ev["memo"] = memo
    return ev


def simple(sid, seq, minute, typ, **kw):
    ev = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(minute), "received_at": ts(minute)}
    ev.update(kw)
    return ev


async def post(c, ev):
    r = await c.post("/decide", content=json.dumps(ev) if not isinstance(ev, (bytes, str)) else ev)
    return r.status_code, r.json()


# ---------------------------------------------------------------- Night 0

def test_night0_all_checks_pass():
    async def go():
        async with client() as c:
            return await replay.replay(str(NIGHT0), "http://t", c)
    passed, total = run(go())
    assert passed == total


# ---------------------------------------------------------------- validation

@pytest.mark.parametrize("mutate,code", [
    (lambda e: "{bad", "MALFORMED_JSON"),
    (lambda e: "[1,2]", "MALFORMED_JSON"),
    (lambda e: {k: v for k, v in e.items() if k != "amount"}, "MISSING_FIELD"),
    (lambda e: dict(e, amount=None), "MISSING_FIELD"),
    (lambda e: dict(e, amount=0), "INVALID_FIELD"),
    (lambda e: dict(e, amount=10.5), "INVALID_FIELD"),
    (lambda e: dict(e, amount="100"), "INVALID_FIELD"),
    (lambda e: dict(e, amount=True), "INVALID_FIELD"),
    (lambda e: dict(e, rail="SWIFT"), "INVALID_FIELD"),
    (lambda e: dict(e, ts="2026-12-10 22:05:00"), "INVALID_FIELD"),
    (lambda e: dict(e, type="TELEPORT"), "UNKNOWN_TYPE"),
    (lambda e: dict(e, session_id="nope"), "UNKNOWN_SESSION"),
    (lambda e: dict(e, account_id="A-404"), "UNKNOWN_ACCOUNT"),
    (lambda e: dict(e, rail="INTERNAL", counterparty=dict(e["counterparty"], account_id="A-404")), "UNKNOWN_ACCOUNT"),
    (lambda e: dict(e, counterparty={k: v for k, v in e["counterparty"].items() if k != "first_seen"}), "MISSING_FIELD"),
])
def test_invalid_events(mutate, code):
    async def go():
        async with client() as c:
            assert (await post(c, start("V", [])))[0] == 200
            ev = mutate(transfer("V", 2, 1, 100))
            status, body = await post(c, ev)
            assert (status, body) == (400, {"error": code})
            # invalid events change nothing: the valid seq 2 still goes through
            status, body = await post(c, transfer("V", 2, 1, 100))
            assert status == 200 and body["balance_after"] == 99900
    sessions.pop("V", None)
    run(go())


# ---------------------------------------------------------------- ordering

def test_duplicate_mismatch_stale_and_gap():
    async def go():
        async with client() as c:
            await post(c, start("O", []))
            first = await post(c, transfer("O", 2, 1, 100))
            assert await post(c, transfer("O", 2, 1, 100)) == first             # duplicate
            dup = transfer("O", 2, 1, 100)
            dup["received_at"] = ts(2)
            assert await post(c, dup) == first                                  # only delivery differs
            assert await post(c, transfer("O", 2, 1, 999)) == (409, {"error": "PAYLOAD_MISMATCH"})
            # seq 3 is lost: seq 4 waits for the gap timeout (300 ms) then proceeds
            status, body = await post(c, transfer("O", 4, 5, 100))
            assert status == 200 and body["balance_after"] == 99800
            assert await post(c, transfer("O", 3, 3, 100)) == (409, {"error": "STALE_SEQ"})
    run(go())


def test_out_of_order_is_applied_in_seq_order():
    async def go():
        async with client() as c:
            await post(c, start("Q", [], accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 150}]))
            # seq 3 arrives first; seq 2 spends the money, so seq 3 must see insufficient funds
            t3 = asyncio.create_task(post(c, transfer("Q", 3, 2, 100)))
            await asyncio.sleep(0.05)
            r2 = await post(c, transfer("Q", 2, 1, 100))
            r3 = await t3
            assert r2[1]["decision"] == "APPROVE"
            assert r3[1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    run(go())


def test_concurrent_rush_never_overdraws():
    async def go():
        async with client() as c:
            await post(c, start("R", [], accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}]))
            evs = [transfer("R", s, s, 100) for s in range(2, 32)]
            res = await asyncio.gather(*(post(c, e) for e in reversed(evs)))
            approved = sum(1 for _, b in res if b["decision"] == "APPROVE")
            assert approved == 10
    run(go())


# ---------------------------------------------------------------- pipeline

BIG = rule("R-BIG", "decline big", {"when": {"fact": "event.amount", "op": "gte", "value": 50000},
                                    "decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True, "stop": True})
HOLDALL = rule("R-HOLD", "hold all", {"when": {"all": []}, "decision": "HOLD",
                                      "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False, "stop": False}, priority=20)


def test_freeze_then_frozen_then_credit_still_lands():
    async def go():
        async with client() as c:
            await post(c, start("F", [BIG]))
            s, b = await post(c, transfer("F", 2, 1, 60000))
            assert b["decision"] == "DECLINE" and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
            assert b["matched_rules"] == ["R-BIG"] and b["facts"] == {}
            s, b = await post(c, transfer("F", 3, 2, 10))
            assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == [] and b["balance_after"] == 100000
            s, b = await post(c, simple("F", 4, 3, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=500, source="Co"))
            assert b["decision"] == "APPROVE" and b["balance_after"] == 100500
    run(go())


def test_hold_capacity_and_verdicts():
    async def go():
        async with client() as c:
            await post(c, start("H", [HOLDALL], cap=1))
            s, b = await post(c, transfer("H", 2, 1, 1000, cp="A-2", rail="INTERNAL"))
            assert b["decision"] == "HOLD" and b["balance_after"] == 99000
            s, b = await post(c, transfer("H", 3, 2, 1000))
            assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert b["matched_rules"] == ["R-HOLD"] and b["balance_after"] == 98000
            # LEGIT captures the internal hold and credits A-2
            await post(c, simple("H", 4, 3, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
            s, b = await post(c, simple("H", 5, 4, "REMITTANCE_IN", customer=CUST2, account_id="A-2", amount=1, source_country="AE"))
            assert b["balance_after"] == 6001
            # next hour: capacity again; FRAUD releases the reservation
            s, b = await post(c, transfer("H", 6, 61, 500, cp="X-BAD"))
            assert b["decision"] == "HOLD" and b["balance_after"] == 97500
            await post(c, simple("H", 7, 62, "ANALYST_VERDICT", ref_seq=6, verdict="FRAUD"))
            await post(c, simple("H", 8, 63, "ANALYST_VERDICT", ref_seq=6, verdict="FRAUD"))  # no effect
            s, b = await post(c, simple("H", 9, 64, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=1, source="Co"))
            assert b["balance_after"] == 98001
            assert "X-BAD" in sessions["H"].confirmed_fraud
    run(go())


def test_features_and_facts():
    text = "feature probe"
    compiler._cache[text] = {"when": {"all": [
        {"fact": "f.failed_logins_30m", "op": "gte", "value": 0},
        {"fact": "f.out_count_10m", "op": "gte", "value": 0},
        {"fact": "f.out_sum_30m_inc", "op": "gte", "value": 0},
        {"fact": "f.senders_15m", "op": "gte", "value": 0},
        {"fact": "f.mins_since_sim_swap", "op": "gte", "value": 0},
        {"fact": "f.last_memo", "op": "eq", "value": "rent"},
        {"fact": "f.card_30m", "op": "is_missing", "value": None},
        {"fact": "counterparty.mins_since_beneficiary_add", "op": "gte", "value": 0},
        {"fact": "counterparty.first_seen_days", "op": "gte", "value": 0},
        {"fact": "txn.amount_pct_of_monthly_avg", "op": "gte", "value": 0},
        {"fact": "account.balance", "op": "gte", "value": 0},
        {"fact": "txn.hour", "op": "gte", "value": 0},
        {"fact": "txn.geo_is_home", "op": "eq", "value": False},
        {"fact": "undefined.risk_score", "op": "is_missing", "value": None},
        {"fact": "event.amount", "op": "gte", "value": 0}]},
        "decision": "APPROVE", "reason": "NONE", "freeze": False, "stop": False}

    async def go():
        async with client() as c:
            await post(c, start("X", [{"id": "P", "priority": 1, "enabled": True, "text": text}]))
            login = dict(customer=CUST, device_id="D-1", geo="Dhaka")
            await post(c, simple("X", 2, 0, "LOGIN", success=False, **login))   # 30-min window edge
            await post(c, simple("X", 3, 5, "SIM_SWAP", customer=CUST))
            await post(c, simple("X", 4, 6, "BENEFICIARY_ADD", customer=CUST,
                                 beneficiary={"account_id": "X-9", "bank": "B", "name": "N"}))
            await post(c, transfer("X", 5, 20, 1000, memo="rent"))
            await post(c, transfer("X", 6, 25, 400, cp="X-9", acct="A-2", cust=CUST2))
            s, b = await post(c, transfer("X", 7, 30, 3000, cp="X-9", first_seen="2026-12-01"))
            f = b["facts"]
            assert f == {
                "f.failed_logins_30m": 1, "f.out_count_10m": 1, "f.out_sum_30m_inc": 4000,
                "f.senders_15m": 2, "f.mins_since_sim_swap": 25, "f.last_memo": "rent", "f.card_30m": None,
                "counterparty.mins_since_beneficiary_add": 24, "counterparty.first_seen_days": 9,
                "txn.amount_pct_of_monthly_avg": 10, "account.balance": 99000, "txn.hour": 22,
                "txn.geo_is_home": False,
            }, f
            assert b["matched_rules"] == ["P"]
    run(go())


def test_leaf_semantics():
    assert leaf("eq", True, 1) is False
    assert leaf("neq", MISSING, 5) is False
    assert leaf("not_in", None, ["BD"]) is False
    assert leaf("not_in", "IN", ["BD"]) is True
    assert leaf("in", 1, [True, "1"]) is False
    assert leaf("gte", True, 1) is False
    assert leaf("contains_any", "Lottery PRIZE", ["prize"]) is True
    assert leaf("contains_any", "x", []) is False
    assert leaf("contains_any", "x", [""]) is True
    assert leaf("contains_any", 5, ["5"]) is False
    assert leaf("is_missing", MISSING, None) is True
    assert leaf("gt", 2**40, 2**39) is True


def test_unreadable_rule_is_skipped_but_event_is_acked(monkeypatch):
    """A rule nobody can compile never matches; the update is still ACKed and the other rules take effect."""
    real = compiler._compile_uncached

    async def flaky(text):
        if text == "unseen text":
            raise compiler.CompileError("nope")
        return await real(text)
    monkeypatch.setattr(compiler, "_compile_uncached", flaky)

    async def go():
        async with client() as c:
            await post(c, start("C", [BIG]))
            upd = simple("C", 2, 1, "RULES_UPDATE", rules={"version": "R2", "default": {"decision": "APPROVE", "reason": "NONE"},
                                                          "rules": [{"id": "Z", "priority": 1, "enabled": True, "text": "unseen text"},
                                                                    rule("R-NEW", "new rule text", {"when": {"fact": "event.amount", "op": "gte", "value": 100}, "decision": "DECLINE", "reason": "NONE", "freeze": False, "stop": False})]})
            first = await post(c, upd)
            assert first[0] == 200 and first[1]["decision"] == "ACK"
            assert await post(c, upd) == first                    # duplicate gets the same answer
            s, b = await post(c, transfer("C", 3, 2, 60000))
            assert b["matched_rules"] == ["R-NEW"]               # R-BIG is gone, R-NEW works, Z never matches
    run(go())


def test_ruleset_with_only_unreadable_rules_falls_back_to_default(monkeypatch):
    async def boom(text):
        raise compiler.CompileError("nope")
    monkeypatch.setattr(compiler, "_compile_uncached", boom)

    async def go():
        async with client() as c:
            s, b = await post(c, start("D", [{"id": "Z", "priority": 1, "enabled": True, "text": "never seen"}],
                                       default={"decision": "HOLD", "reason": "NONE"}))
            assert s == 200 and b["decision"] == "ACK"
            s, b = await post(c, transfer("D", 2, 2, 100))
            assert b["decision"] == "HOLD" and b["matched_rules"] == []
    run(go())


def test_health_and_unknown_route():
    async def go():
        async with client() as c:
            r = await c.get("/health")
            assert r.status_code == 200 and r.json() == {"status": "ok"}
            assert (await c.get("/nope")).status_code == 404
    run(go())


def test_many_consecutive_missing_seqs_give_up_together():
    """Five lost events must cost one gap timeout (not five), or the waiting request would hit the 8 s limit."""
    import time

    async def go():
        async with client() as c:
            await post(c, start("SG", [rule("R1", "ok", {"when": {"any": []}, "decision": "APPROVE", "reason": "NONE",
                                                          "freeze": False, "stop": False})]))
            t0 = time.monotonic()
            status, body = await post(c, transfer("SG", 7, 10, 10))      # seqs 2..6 never arrive
            waited = time.monotonic() - t0
            late = await post(c, transfer("SG", 4, 5, 10))               # a late copy of a given-up seq
            return status, waited, late
    status, waited, late = run(go())
    assert status == 200 and waited < 0.9          # gap_timeout_ms is 300 in these tests
    assert late == (409, {"error": "STALE_SEQ"})


def test_reason_codes_come_only_from_rules_with_the_winning_decision():
    """Organizers: the strictest decision wins, and reason_codes list only the reasons of matched rules with that decision."""
    r_hold = rule("RH", "hold ato", {"when": {"all": []}, "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}, priority=10)
    r_dec = rule("RD", "decline mule", {"when": {"all": []}, "decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False, "stop": False}, priority=20)
    r_dec2 = rule("RE", "decline scam", {"when": {"all": []}, "decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False, "stop": False}, priority=30)
    r_hold2 = rule("RA", "approve none", {"when": {"all": []}, "decision": "APPROVE", "reason": "NONE", "freeze": False, "stop": False}, priority=40)

    async def go():
        async with client() as c:
            await post(c, start("RC", [r_hold, r_dec, r_dec2, r_hold2]))
            return await post(c, transfer("RC", 2, 1, 100))
    status, body = run(go())
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM"]   # not ACCOUNT_TAKEOVER (a HOLD)
    assert body["matched_rules"] == ["RH", "RD", "RE", "RA"]                       # every matched rule is still listed
