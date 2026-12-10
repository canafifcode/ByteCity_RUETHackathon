"""Check the English -> rule compiler on tricky texts, with timings.

    python scripts/compile_check.py

Needs GEMINI_API_KEY (or ANTHROPIC_API_KEY) in the environment or .env.
Each case is compiled cold (the cache is bypassed) and compared with the
hand-compiled answer.

    python scripts/compile_check.py --models   # list Gemini models the key can use
"""
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import compiler  # noqa: E402

if "--models" in sys.argv:
    from google import genai
    _gc = genai.Client(api_key=compiler._GEMINI_KEY)
    for m in _gc.models.list():
        if "gemini" in m.name:
            print(m.name)
    sys.exit(0)
print(f"provider={compiler.PROVIDER} model="
      f"{compiler.GEMINI_MODEL if compiler.PROVIDER == 'gemini' else compiler.MODEL}")

CASES = [
    ("Hold it for the analysts as a social engineering scam, and keep checking the rest, when the customer is elderly and the memo contains any of these, ignoring case: \"gift\", \"prize\", \"lottery\".",
     {"when": {"all": [{"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
                       {"fact": "event.memo", "op": "contains_any", "value": ["gift", "prize", "lottery"]}]},
      "decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False, "stop": False}),
    ("If the number of different accounts that sent transfers to this same payee account in the 15 minutes before this event, this transfer included, is 3 or more, decline it as mule activity and don't check any further rules.",
     {"when": {"fact": "f.senders_15m", "op": "gte", "value": 3},
      "decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False, "stop": True}),
    ("If it is not the case that the merchant's country is one of these: \"BD\", and the same card has made 3 or more card payments of 100 Taka or less in the 10 minutes before this one, decline it as card testing, freeze the account, and don't check any further rules.",
     {"when": {"all": [{"not": {"fact": "event.merchant.country", "op": "in", "value": ["BD"]}},
                       {"fact": "f.small_card_10m", "op": "gte", "value": 3}]},
      "decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True, "stop": True}),
    ("Approve it with no fraud reason and keep checking the rest if whether the payee is new equals the number 1.",
     {"when": {"fact": "counterparty.is_new", "op": "eq", "value": 1},
      "decision": "APPROVE", "reason": "NONE", "freeze": False, "stop": False}),
    ("If the customer's last activity before tonight was 365 days ago or more and the amount is more than 200 percent of what they usually send out in a month, as a whole-number percentage of their average monthly outgoing amount, hold it as a dormant reactivation and keep checking the rest.",
     {"when": {"all": [{"fact": "event.customer.last_active_days", "op": "gte", "value": 365},
                       {"fact": "txn.amount_pct_of_monthly_avg", "op": "gt", "value": 200}]},
      "decision": "HOLD", "reason": "DORMANT_REACTIVATION", "freeze": False, "stop": False}),
    ("Decline it as an account takeover and don't check any further rules when the customer has failed to log in 3 or more times in the 50 minutes before this event.",
     {"when": {"fact": "undefined.failed_logins_50m", "op": "gte", "value": 3},
      "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": True}),
    ("When either the transfer is sent by RTGS or the payee has been confirmed as a fraudster by the bank's analysts, and the total of the outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 30 minutes before this one, this one included, is at least 80000 Taka, hold it for the analysts as mule activity and keep checking the rest.",
     {"when": {"all": [{"any": [{"fact": "event.rail", "op": "eq", "value": "RTGS"},
                                {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}]},
                       {"fact": "f.out_sum_30m_inc", "op": "gte", "value": 80000}]},
      "decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False, "stop": False}),
    ("If the method of the customer's latest password reset is something other than \"SMS_OTP\" and the device the customer last changed to is missing or null, decline it as an account takeover and keep checking the rest.",
     {"when": {"all": [{"fact": "f.last_reset_method", "op": "neq", "value": "SMS_OTP"},
                       {"fact": "f.new_device", "op": "is_missing", "value": None}]},
      "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}),
    ("If all of an empty list of conditions are met, which is always true, approve it with no fraud reason and keep checking the rest.",
     {"when": {"all": []}, "decision": "APPROVE", "reason": "NONE", "freeze": False, "stop": False}),
    ("Hold it for the analysts as an account takeover and keep checking the rest if the customer made 2 or more MFS cash-outs in the 60 minutes before this one and the hour on a Dhaka clock is one of 0, 1, 2 or 3.",
     {"when": {"all": [{"fact": "f.cash_count_60m", "op": "gte", "value": 2},
                       {"fact": "txn.hour", "op": "in", "value": [0, 1, 2, 3]}]},
      "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}),
]


def norm(r: dict) -> str:
    keep = {k: r.get(k) for k in ("when", "decision", "reason", "freeze", "stop")}
    return json.dumps(keep, sort_keys=True)


async def main():
    ok = 0
    times = []
    gap = float(next((a.split('=')[1] for a in sys.argv if a.startswith('--gap=')), 0))
    for i, (text, want) in enumerate(CASES):
        if i and gap:
            await asyncio.sleep(gap)  # stay under a free-tier requests-per-minute quota
        compiler._cache.pop(text, None)
        t0 = time.perf_counter()
        try:
            got = await compiler.compile_text(text)
        except Exception as e:  # noqa: BLE001
            got = {"error": repr(e)}
        dt = time.perf_counter() - t0
        times.append(dt)
        good = norm(got) == norm(want)
        ok += good
        print(f"{'PASS' if good else 'FAIL'} {dt:5.2f}s  {text[:70]}...")
        if not good:
            print("   want", norm(want))
            print("   got ", json.dumps(got, sort_keys=True))
    print(f"\n{ok}/{len(CASES)} correct; slowest {max(times):.2f}s, mean {sum(times)/len(times):.2f}s")


if __name__ == "__main__":
    asyncio.run(main())
