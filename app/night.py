"""One simulated night: ordering, state, ledger and the decision pipeline.

Events are applied strictly in seq order by one runner task per night. A
request waits for its own seq's turn. When the next seq is missing and later
events are waiting, the runner gives the slot up after gap_timeout_ms.
"""
import asyncio
import json
from dataclasses import dataclass, field

from . import compiler
from .features import MISSING, get_fact, is_known
from .rules import SEVERITY, evaluate, facts_of
from .validate import MONEY, MONEY_IN, parse_ts

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def canonical(ev: dict) -> str:
    """Payload identity for duplicate detection (received_at is delivery metadata)."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def epoch(ts: str) -> int:
    return int(parse_ts(ts).timestamp())


@dataclass
class Account:
    balance: int
    customer_id: str
    frozen: bool = False


@dataclass
class Hold:
    account_id: str
    amount: int
    credit_to: str | None  # receiving A- account of an INTERNAL transfer
    open: bool = True


@dataclass
class Pending:
    event: dict
    canon: str
    fut: asyncio.Future
    arrived: float


@dataclass
class Night:
    session_id: str
    gap_s: float = 1.5
    hold_capacity: int = 0
    accounts: dict = field(default_factory=dict)
    rules: list = field(default_factory=list)          # compiled, evaluation order
    default: dict = field(default_factory=lambda: {"decision": "APPROVE", "reason": "NONE"})
    history: list = field(default_factory=list)        # [(event, epoch_ts)]
    events_by_seq: dict = field(default_factory=dict)
    holds: dict = field(default_factory=dict)          # seq -> Hold
    hold_counts: dict = field(default_factory=dict)    # "YYYY-MM-DDTHH" -> n
    confirmed_fraud: set = field(default_factory=set)
    responses: dict = field(default_factory=dict)      # seq -> (status, body)
    payloads: dict = field(default_factory=dict)       # seq -> canonical payload
    skipped: set = field(default_factory=set)
    pending: dict = field(default_factory=dict)        # seq -> Pending
    next_seq: int = 1
    running: bool = False
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    started: bool = False
    rules_gen: int = 0                                  # bumps on every ruleset install

    # ---------------------------------------------------------------- ordering

    async def submit(self, ev: dict) -> tuple[int, dict]:
        seq = ev["seq"]
        canon = canonical(ev)
        if seq in self.responses:
            if self.payloads[seq] != canon:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return self.responses[seq]
        p = self.pending.get(seq)
        if p is not None:
            if p.canon != canon:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await asyncio.shield(p.fut)
        if seq in self.skipped or seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}

        loop = asyncio.get_running_loop()
        p = Pending(ev, canon, loop.create_future(), loop.time())
        self.pending[seq] = p
        if ev["type"] == "RULES_UPDATE":
            compiler.precompile(ev["rules"])
        self.wake.set()
        if not self.running:
            self.running = True
            loop.create_task(self._run())
        return await asyncio.shield(p.fut)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while self.pending:
                if self.next_seq in self.pending:
                    p = self.pending.pop(self.next_seq)
                    try:
                        result = await self._apply(p)
                    except Exception:  # noqa: BLE001 - never leave a request hanging
                        import logging
                        logging.getLogger("night").exception("apply failed")
                        result = (200, dict(ACK))
                    seq = p.event["seq"]
                    self.responses[seq] = result
                    self.payloads[seq] = p.canon
                    if not p.fut.done():
                        p.fut.set_result(result)
                    self.next_seq += 1
                    continue
                # The next seq is missing while later events wait: give it a
                # bounded time to arrive, then give the slot up.
                deadline = loop.time() + self.gap_s
                while self.next_seq not in self.pending:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    self.wake.clear()
                    try:
                        await asyncio.wait_for(self.wake.wait(), remaining)
                    except asyncio.TimeoutError:
                        pass
                if self.next_seq not in self.pending:
                    # Give up every missing seq below the earliest waiting event at once: waiting
                    # gap_s per missing seq could exceed the 8 s HTTP timeout of the waiting request.
                    lowest = min(self.pending)
                    self.skipped.update(range(self.next_seq, lowest))
                    self.next_seq = lowest
        finally:
            self.running = False
            if self.pending:  # something arrived as we were exiting
                self.running = True
                loop.create_task(self._run())

    # ---------------------------------------------------------------- applying

    async def _apply(self, p: Pending) -> tuple[int, dict]:
        ev = p.event
        typ = ev["type"]
        t = epoch(ev["ts"])
        if typ == "SESSION_START":
            result = await self._session_start(ev, p.arrived)
        elif typ == "RULES_UPDATE":
            result = await self._rules_update(ev, p.arrived)
        elif typ in MONEY:
            result = (200, self._money(ev, t))
        elif typ == "ANALYST_VERDICT":
            self._verdict(ev)
            result = (200, dict(ACK))
        else:
            result = (200, dict(ACK))
        self.history.append((ev, t))
        self.events_by_seq[ev["seq"]] = ev
        return result

    def _late_rule(self, gen: int, rule: dict) -> None:
        """A rule of the current ruleset that compiled after its deadline joins it now."""
        if gen != self.rules_gen or any(r["id"] == rule["id"] for r in self.rules):
            return  # a newer ruleset replaced this one, or it is already there
        self.rules = sorted(self.rules + [rule], key=lambda r: (r.get("priority", 0), str(r.get("id", ""))))

    async def _install(self, ruleset: dict, arrived: float) -> bool:
        deadline = arrived + compiler.COMPILE_BUDGET_S
        self.rules_gen += 1
        gen = self.rules_gen
        try:
            compiled = await compiler.compile_ruleset(
                ruleset, deadline, on_late=lambda rule: self._late_rule(gen, rule))
        except compiler.CompileError:
            return False
        self.rules = compiled
        self.default = ruleset.get("default") or self.default
        return True

    async def _session_start(self, ev: dict, arrived: float) -> tuple[int, dict]:
        cfg = ev["config"]
        self.gap_s = cfg["gap_timeout_ms"] / 1000.0
        self.hold_capacity = cfg["hold_capacity_per_hour"]
        for a in cfg["accounts"]:
            self.accounts[a["account_id"]] = Account(a["balance"], a["customer_id"])
        self.default = cfg["rules"].get("default") or self.default
        self.rules = []
        self.started = True
        if not await self._install(cfg["rules"], arrived):
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, dict(ACK)

    async def _rules_update(self, ev: dict, arrived: float) -> tuple[int, dict]:
        if not await self._install(ev["rules"], arrived):
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, dict(ACK)

    def _verdict(self, ev: dict) -> None:
        ref = ev["ref_seq"]
        hold = self.holds.get(ref)
        if hold is not None and hold.open and ref < ev["seq"]:
            hold.open = False
            if ev["verdict"] == "FRAUD":
                self.accounts[hold.account_id].balance += hold.amount   # released
            elif hold.credit_to in self.accounts:
                self.accounts[hold.credit_to].balance += hold.amount    # captured
        if ev["verdict"] == "FRAUD":
            target = self.events_by_seq.get(ref)
            if target is not None and target["type"] == "TRANSFER":
                self.confirmed_fraud.add(target["counterparty"]["account_id"])

    # ---------------------------------------------------------------- pipeline

    def _money(self, ev: dict, t: int) -> dict:
        acct = self.accounts[ev["account_id"]]
        amount = ev["amount"]

        def out(decision, reasons, matched=(), actions=(), facts=None, why=""):
            body = {"decision": decision, "reason_codes": list(reasons),
                    "matched_rules": list(matched), "actions": list(actions),
                    "balance_after": acct.balance}
            if facts is not None:
                body["facts"] = facts
            body["explanation"] = why
            return body

        # 1. Money coming in
        if ev["type"] in MONEY_IN:
            acct.balance += amount
            return out("APPROVE", ["NONE"], why=f"Credit of {amount} Taka; money coming in is always approved.")
        # 2. Frozen account
        if acct.frozen:
            return out("DECLINE", ["ACCOUNT_FROZEN"], why=f"Account {ev['account_id']} is frozen.")
        # 3. Funds
        if acct.balance < amount:
            return out("DECLINE", ["INSUFFICIENT_FUNDS"],
                       why=f"Available balance {acct.balance} is lower than the amount {amount}.")

        # 4. Rule engine
        cache: dict = {}

        def get(name):
            if name not in cache:
                cache[name] = get_fact(name, ev, t, self)
            return cache[name]

        matched = []
        for rule in self.rules:
            if evaluate(rule["when"], get):
                matched.append(rule)
                if rule["stop"]:
                    break

        names: list = []
        for rule in self.rules:
            facts_of(rule["when"], names)
        facts = {}
        for n in names:
            if is_known(n):
                v = get(n)
                facts[n] = None if v is MISSING else v

        if matched:
            decision = max((r["decision"] for r in matched), key=SEVERITY.__getitem__)
            # Organizers' clarification: reason_codes come only from matched rules whose decision is the
            # winning decision, in evaluation order, without repeats.
            reasons = []
            for r in matched:
                if r["decision"] == decision and r["reason"] != "NONE" and r["reason"] not in reasons:
                    reasons.append(r["reason"])
            reasons = reasons or ["NONE"]
        else:
            decision = self.default.get("decision", "APPROVE")
            reasons = [self.default.get("reason", "NONE")]
        matched_ids = [r["id"] for r in matched]

        # 5. Hold capacity (per Dhaka clock hour in which the event happened)
        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.hold_counts.get(hour, 0) >= self.hold_capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hold_counts[hour] = self.hold_counts.get(hour, 0) + 1

        # 6. Freeze
        actions = []
        if decision == "DECLINE" and any(r["decision"] == "DECLINE" and r.get("freeze") for r in matched):
            acct.frozen = True
            actions = [{"type": "FREEZE", "account_id": ev["account_id"]}]

        # 7. Apply
        credit_to = None
        if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
            credit_to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            acct.balance -= amount
            if credit_to in self.accounts:
                self.accounts[credit_to].balance += amount
        elif decision == "HOLD":
            acct.balance -= amount
            self.holds[ev["seq"]] = Hold(ev["account_id"], amount, credit_to)

        shown = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        if matched:
            why = (f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)})"
                   + (f"; facts: {shown}." if shown else "."))
        else:
            why = f"No rule matched; default {decision} ({', '.join(reasons)})" + (f"; facts: {shown}." if shown else ".")
        return out(decision, reasons, matched_ids, actions, facts, why)
