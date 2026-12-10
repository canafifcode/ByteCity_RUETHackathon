"""Turn the desk's spoken English rules into compiled rules (Rule Language §1).

Each enabled rule text is compiled by an LLM (Gemini or Claude, whichever key is
set) into the JSON rule language, then
shape-checked. Results are cached by exact text, and concurrent requests for
the same text share one call. Rulesets are compiled with all rules in parallel.
"""
import asyncio
import json
import logging
import os
import re

from .parser import parse_rule
from .features import is_known
from .rules import check_compiled

log = logging.getLogger("compiler")


def _load_dotenv(path: str = ".env") -> None:
    """Read KEY=VALUE lines from .env (gitignored) without overriding real env vars."""
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

# Provider: LLM_PROVIDER=gemini|claude, else whichever API key is present (Gemini first).
# Keys: GEMINI_API_KEYS=k1,k2,... (each Google project has its own quota) and/or GEMINI_API_KEY.
_GEMINI_KEYS = list(dict.fromkeys(k.strip() for var in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY")
                                   for k in os.environ.get(var, "").split(",") if k.strip()))
_GEMINI_KEY = _GEMINI_KEYS[0] if _GEMINI_KEYS else None
PROVIDER = os.environ.get("LLM_PROVIDER") or ("gemini" if _GEMINI_KEY else "claude")
# Fallback chain: each model has its own free-tier requests-per-minute quota, and any
# one of them may be overloaded (503). A model that fails that way is skipped for a while.
GEMINI_MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_MODELS",
    "gemini-3.5-flash-lite,gemini-2.5-flash,gemini-3.8-flash,gemini-3.7-flash,"
    "gemini-3.6-flash,gemini-3.5-flash,gemini-3.1-flash-lite").split(",") if m.strip()]
GEMINI_MODEL = GEMINI_MODELS[0]
GEMINI_CALL_S = float(os.environ.get("GEMINI_CALL_S", "4"))  # per-attempt limit
GEMINI_HEDGE_S = float(os.environ.get("GEMINI_HEDGE_S", "2"))  # no answer by then: ask another model too
GEMINI_PARALLEL = int(os.environ.get("GEMINI_PARALLEL", "2"))  # most attempts in flight for one rule
GEMINI_THINKING = os.environ.get("GEMINI_THINKING", "LOW")  # MINIMAL/LOW/MEDIUM/HIGH; "" to omit
MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("CLAUDE_EFFORT", "low")
FAST = os.environ.get("CLAUDE_FAST", "1") == "1"
COMPILE_BUDGET_S = float(os.environ.get("COMPILE_BUDGET_S", "6.8"))
PARSER_FIRST = os.environ.get("PARSER_FIRST", "1") == "1"  # strict local parser before the LLM

SYSTEM_PROMPT = r"""You compile one fraud rule, spoken in English by a bank's risk desk, into an exact JSON rule. Reply with ONLY the JSON object, no prose, no code fences.

OUTPUT FORMAT
{"when": <condition>, "decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false, "stop": true|false}
condition := {"fact": <keyword>, "op": <operator>, "value": <JSON value>}
           | {"all": [condition, ...]} | {"any": [condition, ...]} | {"not": condition}
reason := ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE

OPERATORS
eq, neq (value has the same JSON type as the fact); gt, gte, lt, lte (integer value); in, not_in (array value); contains_any (array of strings, substring match ignoring case); is_missing (value: null).

HOW THE DESK SPEAKS (always true, use it to decode)
- Every fact is named by its meaning, with enough detail that exactly one keyword below fits. Match the WHOLE meaning: event types counted, filter, key (same account / customer / card / device / payee account), window in minutes, and whether the current event counts ("including this one" / "this one also counts" vs "before this one").
- "Outgoing payments" always lists their four kinds (transfers, MFS cash-outs, card payments, bill payments) -> the f.out_* / f.mins_since_out keywords.
- Numbers are digits exactly as in the rule; copy them exactly (they may be negative or larger than 32 bits). "Taka"/"minutes" may follow.
- Open text values (memo words, names, places, categories, reset methods) are in double quotes: copy exactly, keeping case, spacing and Bangla.
- Published enum values may be said in plain words that fit exactly one value: rails NPSB/BEFTN/RTGS/INTERNAL ("sent by RTGS", "an internal transfer"), segments STUDENT/SALARIED/BUSINESS/ELDERLY/EXPAT_FAMILY/GENERAL ("elderly customers" -> "ELDERLY", "expat families" -> "EXPAT_FAMILY"), age bands "18-25"/"26-35"/"36-45"/"46-59"/"60+" ("aged 60 or more" -> "60+"), entry modes ONLINE/POS, verdicts FRAUD/LEGIT, event types (keyword table). Use the exact enum string.
- Types: booleans are true/false, null is null. When the desk names a type that differs from the fact's type ("the number 1", "the string \"7000\""), emit exactly that JSON type (e.g. 1 or "7000") even though it will never match.
- Boundaries: "X or more"/"at least X" -> gte; "X or less"/"no more than X" -> lte; "more than X" -> gt; "less than X" -> lt.
- "is not equal to" / "is something other than" -> neq. "it is not the case that ..." -> {"not": ...} over exactly the group it covers. "is missing or null" -> is_missing.
- "is one of" -> in; "is none of" -> not_in (keep every element in order, also for one element). "contains any of these, ignoring case: ..." -> contains_any. An empty list is said as such ("one of an empty list of values, which is never true") -> value [].
- Grouping: "both A and B" / "all of these: ..." / a spoken list of things that must all hold -> all; "either A or B" / "any one of these: ..." -> any. "all of an empty list of conditions are met, which is always true" -> {"all": []}; an empty any -> {"any": []}. Preserve the nesting exactly as said.
- Nothing extra: encode every stated condition and nothing else. Do NOT add event.type checks unless the text states the event type as its own condition. A phrase like "it's a transfer to a payee they have never paid before" is exactly the keyword counterparty.is_new eq true (its meaning already includes the transfer).
- Facts that do not exist: if the text names something the keyword table does not define (a risk score, a window the table does not list, e.g. failed logins in the last 50 minutes), use the fact "undefined.<short_name>" with the stated op and value. Never substitute a nearby keyword.
- Outcome words: "approve it" / "hold it (for the analysts)" / "decline it" -> decision. Reason: "as an account takeover" -> ACCOUNT_TAKEOVER, "as mule activity" -> MULE_ACTIVITY, "as a social engineering scam" -> SOCIAL_ENGINEERING_SCAM, "as card testing" -> CARD_TESTING, "as a dormant reactivation" -> DORMANT_REACTIVATION, "with no fraud reason" -> NONE. "and freeze the account" -> freeze true (otherwise false). "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- The reason code or memo may hint at a purpose; the text decides. Enforce exactly what is said.

KEYWORD TABLE
Event types (values of event.type): LOGIN (login), DEVICE_CHANGE (device change), SIM_SWAP (SIM swap), PASSWORD_RESET (password reset), BENEFICIARY_ADD (beneficiary add: customer saved a new payee), TRANSFER (transfer), MFS_CASHOUT (MFS cash-out), CARD_TXN (card payment), BILL_PAY (bill payment), SALARY_CREDIT (salary credit), REMITTANCE_IN (incoming remittance), ANALYST_VERDICT (analyst verdict).

Event fields of the current event:
event.type; event.amount (whole Taka); event.account_id (customer's own account); event.customer.id; event.customer.segment; event.customer.age_band; event.customer.account_age_days; event.customer.last_active_days (days since last active before tonight); event.customer.avg_monthly_out (average monthly outgoing amount); event.customer.home_geo (usual city/district); event.geo (where this event was made); event.device_id (device used); event.rail; event.memo (free text the customer wrote); event.counterparty.account_id / .bank / .name / .first_seen (payee of a transfer; first_seen = date first paid or null); event.agent_id (MFS agent); event.card_id; event.merchant.id / .category / .country; event.entry_mode (ONLINE or POS); event.biller_category; event.source (who paid the salary); event.source_country (where the remittance came from); event.success (whether the login worked); event.old_device_id; event.new_device_id; event.method (how the password was reset); event.beneficiary.account_id / .bank / .name; event.ref_seq; event.verdict.

Built-in facts:
account.balance = what the customer could still spend from the account just before this event.
txn.hour = hour a Dhaka clock showed when the event happened, 0-23.
txn.geo_is_home = whether geo is exactly the customer's home_geo (boolean).
txn.amount_pct_of_monthly_avg = floor(amount x 100 / max(1, avg_monthly_out)), i.e. the amount as a percentage of the customer's average monthly outgoing amount.
counterparty.is_new = whether this is a transfer to a payee this customer has never paid before (boolean).
counterparty.first_seen_days = how many days ago (Dhaka calendar) the customer first paid this payee.
counterparty.confirmed_fraud = whether the bank's analysts have confirmed this payee as a fraudster (boolean).
counterparty.mins_since_beneficiary_add = full minutes since this customer last added this payee as a beneficiary.

Features (all windows include both ends; "earlier" = before this event):
f.agents_90m = number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before this event; the current event also counts.
f.bills_20m = number of earlier bill payments of the same account in the 20 minutes before this event; current does not count.
f.card_30m = number of earlier card payments of the same card in the 30 minutes before; current does not count.
f.card_cnt_5m = number of earlier card payments of the same card in the 5 minutes before; current does not count.
f.card_count_10m = number of earlier card payments of the same card in the 10 minutes before; current does not count.
f.card_max_120m = largest amount among card payments of the same card in the 120 minutes before; the current event also counts.
f.card_max_30m = largest amount among earlier card payments of the same card in the 30 minutes before; current does not count.
f.card_txn_15m = number of earlier card payments of the same card in the 15 minutes before; current does not count.
f.cash_count_60m = number of earlier MFS cash-outs of the same CUSTOMER in the 60 minutes before; current does not count.
f.cash_max_45m = largest amount among earlier MFS cash-outs of the same account in the 45 minutes before; current does not count.
f.cashouts_10m = number of earlier MFS cash-outs of the same account in the 10 minutes before; current does not count.
f.cp_senders_30m = number of different sending accounts among transfers to the same payee account in the 30 minutes before; the current event also counts.
f.cust_amt_60m = sum of amounts over earlier transfers or logins of the same customer in the 60 minutes before; current does not count.
f.dev_big_60m = number of earlier transfers or MFS cash-outs from the same device whose amount is at least 10000, in the 60 minutes before; current does not count.
f.dev_fail_30m = number of earlier failed logins on the same DEVICE in the 30 minutes before; current does not count.
f.dev_people_60m = number of different customers among earlier logins or transfers on the same device in the 60 minutes before; current does not count.
f.devices_60m = number of different devices among earlier logins of the same customer in the 60 minutes before; current does not count.
f.failed_25m = number of earlier failed logins of the same customer in the 25 minutes before; current does not count.
f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m = number of earlier failed logins of the same customer in the 20/30/45/60 minutes before; current does not count. (No other window exists.)
f.last_memo = memo of the latest earlier transfer of the same account.
f.last_out_memo = memo of the latest earlier transfer or MFS cash-out of the same account.
f.last_reset_method = method of the latest earlier password reset of the same customer.
f.mins_since_device_change = whole minutes since the latest earlier device change of the same customer.
f.mins_since_fail = whole minutes since the latest earlier failed login of the same customer.
f.mins_since_login = whole minutes since the latest earlier successful login of the same customer.
f.mins_since_out = whole minutes since the latest earlier outgoing payment (transfer, MFS cash-out, card payment or bill payment) of the same account.
f.mins_since_reset = whole minutes since the latest earlier password reset of the same customer.
f.mins_since_sim_swap = whole minutes since the customer's latest earlier SIM swap ("SIM was swapped N minutes ago or less" -> lte N).
f.new_device = the new device of the latest earlier device change of the same customer.
f.out_cnt_60m = number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before; current does not count.
f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m = number of earlier outgoing payments (four kinds) of the same account in the 10/15/20/25/30 minutes before; current does not count. (No other window exists; 60 is f.out_cnt_60m.)
f.out_new_sum_90m = sum of amounts over earlier transfers of the same account to payees never paid before (first_seen null), in the 90 minutes before; current does not count.
f.out_sum_30m_inc = sum of amounts over outgoing payments (four kinds) of the same account in the 30 minutes before; the current event ALSO counts.
f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m = sum of amounts over earlier outgoing payments (four kinds) of the same account in the 15/30/60/90 minutes before; current does not count.
f.payers_60m = number of different sending accounts among earlier transfers to the same payee account in the 60 minutes before; current does NOT count.
f.senders_15m = number of different sending accounts among transfers to the same payee account in the 15 minutes before; the current event also counts.
f.senders_to_cp_60m = number of different sending accounts among transfers to the same payee account in the 60 minutes before; the current event ALSO counts.
f.small_card_10m = number of earlier card payments of the same card whose amount is at most 100, in the 10 minutes before; current does not count.
f.tr_max_60m = largest amount among earlier transfers of the same account in the 60 minutes before; current does not count.

EXAMPLE
Text: "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
Output: {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": true}, {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}, "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true, "stop": true}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}, {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}, "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false, "stop": false}
"""

# Known texts (the published Night 0 rules) so tests and warm-up need no API call.
_SEED = {
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.":
        {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": True}, {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}, "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True},
    "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules.":
        {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": True}, {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}, "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True},
    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.":
        {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}, {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}, "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False},
}

_cache: dict[str, dict] = dict(_SEED)
_inflight: dict[str, asyncio.Future] = {}
_late_tasks: set = set()  # keeps background late compiles referenced
_client = None
_gclients: dict[int, object] = {}  # key index -> client


class CompileError(Exception):
    pass


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.AsyncAnthropic(max_retries=1, timeout=COMPILE_BUDGET_S)
    return _client


def _get_gemini(key: int = 0):
    if key not in _gclients:
        from google import genai
        from google.genai import types
        _gclients[key] = genai.Client(api_key=_GEMINI_KEYS[key],
                                http_options=types.HttpOptions(
                                    timeout=10_000,  # API minimum; our budget is enforced by wait_for
                                    retry_options=types.HttpRetryOptions(attempts=1)))  # we fall back ourselves
    return _gclients[key]


# Event fields of the keyword table (Rule Language), for checking the model's fact names.
EVENT_FIELDS = {"event." + f for f in (
    "type amount account_id customer.id customer.segment customer.age_band customer.account_age_days "
    "customer.last_active_days customer.avg_monthly_out customer.home_geo geo device_id rail memo "
    "counterparty.account_id counterparty.bank counterparty.name counterparty.first_seen agent_id card_id "
    "merchant.id merchant.category merchant.country entry_mode biller_category source source_country "
    "success old_device_id new_device_id method beneficiary.account_id beneficiary.bank beneficiary.name "
    "ref_seq verdict").split()}


def _fix_facts(cond: dict) -> None:
    """Repair a dropped "event." prefix; reject any other fact name the table doesn't have."""
    for k in ("all", "any"):
        for c in cond.get(k, []):
            _fix_facts(c)
    if "not" in cond:
        _fix_facts(cond["not"])
    f = cond.get("fact")
    if not isinstance(f, str) or "fact" not in cond:
        return
    if f in EVENT_FIELDS or is_known(f) or f.startswith("undefined."):
        return
    if "event." + f in EVENT_FIELDS:
        cond["fact"] = "event." + f
        return
    raise CompileError(f"unknown fact {f!r}")


def _finish(reply: str) -> dict:
    rule = _extract_json(reply)
    rule.setdefault("freeze", False)
    if rule.get("decision") != "DECLINE":
        rule["freeze"] = False
    check_compiled(rule)
    _fix_facts(rule["when"])
    return rule


def _user_msg(text: str) -> str:
    return f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"


async def _call_gemini(text: str, thinking: str, model: str | None = None, key: int = 0) -> dict:
    from google.genai import types
    cfg = dict(system_instruction=SYSTEM_PROMPT, temperature=0,
               response_mime_type="application/json", max_output_tokens=8000)
    if thinking:
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking)
    resp = await _get_gemini(key).aio.models.generate_content(
        model=model or GEMINI_MODEL, contents=_user_msg(text), config=types.GenerateContentConfig(**cfg))
    if not resp.text:
        raise CompileError("empty reply")
    return _finish(resp.text)


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise CompileError("no JSON object in reply")
    return json.loads(text[start:end + 1])


async def _call_claude(text: str, fast: bool) -> dict:
    client = _get_client()
    kwargs = dict(
        model=MODEL,
        max_tokens=8000,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"}],
        output_config={"effort": EFFORT},
    )
    if fast:
        kwargs["speed"] = "fast"
    resp = await client.messages.create(**kwargs)
    if resp.stop_reason == "refusal":
        raise CompileError("refusal")
    return _finish("".join(b.text for b in resp.content if b.type == "text"))


def _mark_undefined(cond: dict) -> None:
    """An f.* name the keyword table lacks (e.g. a 50-minute window) becomes undefined.<name>."""
    for k in ("all", "any"):
        for c in cond.get(k, []):
            _mark_undefined(c)
    if "not" in cond:
        _mark_undefined(cond["not"])
    f = cond.get("fact")
    if isinstance(f, str) and f.startswith("f.") and not is_known(f):
        cond["fact"] = "undefined." + f[2:]


def _parse_local(text: str):
    """Strict deterministic parser: a compiled rule, or None if any part of the text is not understood."""
    try:
        rule = parse_rule(text)
        if rule is not None:
            _mark_undefined(rule["when"])
            check_compiled(rule)
        return rule
    except Exception:  # noqa: BLE001 - the LLM is the fallback
        return None


async def _compile_uncached(text: str) -> dict:
    if PARSER_FIRST:
        rule = _parse_local(text)
        if rule is not None:
            return rule
    if PROVIDER == "gemini":
        return await _compile_gemini(text)
    import anthropic
    last = None
    fast = FAST
    for _ in range(2):
        try:
            return await _call_claude(text, fast)
        except (anthropic.RateLimitError, anthropic.BadRequestError) as e:
            last = e
            fast = False  # fast mode unavailable or rate limited: standard speed
        except (CompileError, ValueError, json.JSONDecodeError) as e:
            last = e
        except anthropic.APIError as e:
            last = e
    raise CompileError(f"could not compile: {last!r}")


_cooldown: dict[tuple, float] = {}  # (key index, model) -> loop time until which it is skipped
_no_thinking: set[str] = set()       # models that reject thinking_level
_turn = 0                             # rotates the first key tried, to spread quota over keys


def _pick(busy: set, bad_models: set, now: float):
    """Next (key, model) to try: models in preference order, keys rotated; None if all unavailable."""
    global _turn
    n = len(_GEMINI_KEYS)
    busy_models = {m for _, m in busy}
    # A hedge should use a different model (overload is per model); reuse one only if nothing else is free.
    for avoid in (busy_models, set()):
        for model in GEMINI_MODELS:
            if model in bad_models or model in avoid:
                continue
            for i in range(n):
                key = (_turn + i) % n
                if (key, model) not in busy and _cooldown.get((key, model), 0) <= now:
                    _turn += 1
                    return key, model
    return None


async def _attempt(text: str, key: int, model: str) -> dict:
    from google.genai import errors
    thinking = "" if model in _no_thinking else GEMINI_THINKING
    try:
        return await asyncio.wait_for(_call_gemini(text, thinking, model, key), GEMINI_CALL_S)
    except errors.APIError as e:
        if getattr(e, "code", 0) == 400 and thinking and "thinking" in str(e).lower():
            _no_thinking.add(model)  # this model rejects thinking_level: once more without it
            return await asyncio.wait_for(_call_gemini(text, "", model, key), GEMINI_CALL_S)
        raise


async def _compile_gemini(text: str) -> dict:
    """Compile with Gemini, spreading over keys and models.

    One attempt starts; if it has not answered after GEMINI_HEDGE_S, a second one
    (another model or key) starts too, and the first valid answer wins. A (key,
    model) that is rate limited, overloaded, slow or gone is skipped for a while.
    The request's deadline (asyncio.wait_for in compile_ruleset) usually ends this
    sooner than give_up.
    """
    from google.genai import errors
    loop = asyncio.get_running_loop()
    give_up = loop.time() + COMPILE_BUDGET_S + 2
    running: dict[asyncio.Task, tuple] = {}
    bad_models: set = set()  # gave unusable output for this text
    last = None
    last_start = -1e9
    try:
        while True:
            now = loop.time()
            if now < give_up and (not running or (len(running) < GEMINI_PARALLEL
                                                  and now - last_start >= GEMINI_HEDGE_S)):
                pick = _pick(set(running.values()), bad_models, now)
                if pick:
                    running[asyncio.ensure_future(_attempt(text, *pick))] = pick
                    last_start = now
            if not running:
                if now >= give_up:
                    raise CompileError(f"could not compile: {last!r}")
                waits = [_cooldown.get((k, m), 0) for k in range(len(_GEMINI_KEYS))
                         for m in GEMINI_MODELS if m not in bad_models]
                if not waits:
                    raise CompileError(f"could not compile: {last!r}")
                await asyncio.sleep(min(1.0, max(0.05, min(waits) - now)))
                continue
            timeout = None
            if len(running) < GEMINI_PARALLEL and now < give_up:
                timeout = max(0.05, last_start + GEMINI_HEDGE_S - now)
            done, _ = await asyncio.wait(running, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                key, model = running.pop(task)
                try:
                    return task.result()
                except asyncio.TimeoutError as e:  # slow: let it rest briefly
                    last = e
                    _cooldown[(key, model)] = loop.time() + 10
                except errors.APIError as e:
                    last = e
                    code = getattr(e, "code", 0)
                    if code == 429:
                        _cooldown[(key, model)] = loop.time() + 20
                    elif code in (400, 401, 403, 404):
                        _cooldown[(key, model)] = loop.time() + 3600
                    else:  # 5xx: overloaded
                        _cooldown[(key, model)] = loop.time() + 10
                except (CompileError, ValueError) as e:  # bad JSON or bad rule shape
                    last = e
                    bad_models.add(model)
                except Exception as e:  # noqa: BLE001 - network errors etc.
                    last = e
                    _cooldown[(key, model)] = loop.time() + 5
    finally:
        for task in running:
            task.cancel()


async def compile_text(text: str) -> dict:
    if text in _cache:
        return _cache[text]
    fut = _inflight.get(text)
    if fut is None:
        fut = asyncio.get_running_loop().create_future()
        _inflight[text] = fut

        async def run():
            try:
                rule = await _compile_uncached(text)
                _cache[text] = rule
                fut.set_result(rule)
            except Exception as e:  # noqa: BLE001 - every failure becomes a 422
                log.warning("compile failed: %r for %r", e, text[:120])
                fut.set_exception(e)
            finally:
                _inflight.pop(text, None)

        asyncio.get_running_loop().create_task(run())
    return await asyncio.shield(fut)


def precompile(ruleset: dict) -> None:
    """Start compiling a ruleset's enabled texts in the background."""
    for r in ruleset.get("rules", []):
        if isinstance(r, dict) and r.get("enabled") and isinstance(r.get("text"), str):
            t = r["text"]
            if t not in _cache and t not in _inflight:
                task = asyncio.get_running_loop().create_task(compile_text(t))
                task.add_done_callback(lambda tk: tk.exception() if not tk.cancelled() else None)


LATE_RETRY_S = float(os.environ.get("LATE_RETRY_S", "300"))  # keep trying a missed rule this long


async def _compile_late(text: str, meta: dict, first: asyncio.Future, on_late) -> None:
    """Finish (or retry) a rule that missed its deadline, then hand it to on_late."""
    loop = asyncio.get_running_loop()
    stop_at = loop.time() + LATE_RETRY_S
    rule = None
    try:
        rule = await first
    except Exception:  # noqa: BLE001
        pass
    delay = 1.0
    while rule is None and loop.time() < stop_at:
        await asyncio.sleep(delay)
        delay = min(delay * 2, 15.0)
        try:
            rule = await compile_text(text)
        except Exception:  # noqa: BLE001
            rule = None
    if rule is None:
        log.error("rule %s never compiled: %r", meta["id"], text[:120])
        return
    log.warning("rule %s compiled late; installing it now", meta["id"])
    on_late(dict(rule, **meta))


async def compile_ruleset(ruleset: dict, deadline: float, on_late=None) -> list[dict]:
    """Compiled enabled rules in evaluation order.

    A rule that cannot be compiled (both the local parser and the LLM failed, or time ran out) is left out:
    it never matches. The other rules of the ruleset still take effect and the event is still ACKed, because a
    422 would fail the event's checks and leave stale (or no) rules in force for the rest of the night.
    If on_late is given, such a rule keeps compiling in the background and on_late(rule) is called
    when it is ready, so it applies to the night's later events.
    """
    enabled = [r for r in ruleset.get("rules", []) if isinstance(r, dict) and r.get("enabled") is True]
    enabled.sort(key=lambda r: (r.get("priority", 0), str(r.get("id", ""))))
    loop = asyncio.get_running_loop()
    tasks = [asyncio.ensure_future(compile_text(r.get("text", ""))) for r in enabled]
    if tasks:
        await asyncio.wait(tasks, timeout=max(0.05, deadline - loop.time()))
    compiled = []
    for r, t in zip(enabled, tasks):
        if t.done() and not t.cancelled() and t.exception() is None:
            compiled.append(dict(t.result(), id=r["id"], priority=r.get("priority", 0)))
            continue
        if t.done():
            t.cancelled() or t.exception()  # mark the exception as retrieved
        log.error("rule %s skipped: could not be compiled in time: %r", r.get("id"), str(r.get("text", ""))[:120])
        if on_late is not None:
            meta = {"id": r["id"], "priority": r.get("priority", 0)}
            late = asyncio.ensure_future(_compile_late(str(r.get("text", "")), meta, t, on_late))
            _late_tasks.add(late)
            late.add_done_callback(_late_tasks.discard)
        elif not t.done():
            t.cancel()
    return compiled
