"""Gemini fallback behaviour with a fake API: key rotation, hedged requests, late rules.

No network calls: compiler._call_gemini is replaced by fakes.
"""
import asyncio
import time

import pytest
from google.genai import errors

from app import compiler
from app.night import Night

RULE = {"when": {"fact": "event.amount", "op": "gte", "value": 1}, "decision": "HOLD",
        "reason": "NONE", "freeze": False, "stop": False}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(compiler, "_cache", {})
    monkeypatch.setattr(compiler, "_inflight", {})
    monkeypatch.setattr(compiler, "_cooldown", {})
    monkeypatch.setattr(compiler, "_GEMINI_KEYS", ["k0", "k1"])
    monkeypatch.setattr(compiler, "GEMINI_MODELS", ["m0", "m1"])
    monkeypatch.setattr(compiler, "PROVIDER", "gemini")
    monkeypatch.setattr(compiler, "PARSER_FIRST", False)


def test_rate_limited_key_falls_over_to_the_next_key(monkeypatch):
    calls = []

    async def fake(text, thinking, model, key):
        calls.append((key, model))
        if key == 0:
            raise errors.APIError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})
        return dict(RULE)

    monkeypatch.setattr(compiler, "_call_gemini", fake)
    monkeypatch.setattr(compiler, "_turn", 0)
    assert asyncio.run(compiler.compile_text("t1")) == RULE
    assert calls[0][0] == 0 and calls[-1][0] == 1
    assert compiler._cooldown[(0, "m0")] > 0  # the limited pair rests


def test_slow_model_is_hedged(monkeypatch):
    monkeypatch.setattr(compiler, "GEMINI_HEDGE_S", 0.1)

    async def fake(text, thinking, model, key):
        if model == "m0":
            await asyncio.sleep(3)
        return dict(RULE, reason="MULE_ACTIVITY" if model == "m0" else "NONE")

    monkeypatch.setattr(compiler, "_call_gemini", fake)
    t0 = time.perf_counter()
    rule = asyncio.run(compiler.compile_text("t2"))
    assert time.perf_counter() - t0 < 1.0
    assert rule["reason"] == "NONE"  # came from the hedge, not the slow first attempt


def test_bad_output_moves_to_another_model(monkeypatch):
    async def fake(text, thinking, model, key):
        if model == "m0":
            raise compiler.CompileError("unknown fact 'f.made_up'")
        return dict(RULE)

    monkeypatch.setattr(compiler, "_call_gemini", fake)
    assert asyncio.run(compiler.compile_text("t3")) == RULE


def test_rule_that_misses_the_deadline_is_installed_later(monkeypatch):
    async def slow(text):
        await asyncio.sleep(0.3)
        return dict(RULE)

    monkeypatch.setattr(compiler, "_compile_uncached", slow)
    ruleset = {"rules": [{"id": "R1", "priority": 5, "enabled": True, "text": "slow rule"}]}

    async def scenario():
        night = Night("s")
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(compiler, "COMPILE_BUDGET_S", 0.05)
        assert await night._install(ruleset, loop.time())
        assert night.rules == []          # missed the deadline: not in force yet
        await asyncio.sleep(0.5)
        return night

    night = asyncio.run(scenario())
    assert [r["id"] for r in night.rules] == ["R1"]
    assert night.rules[0]["priority"] == 5


def test_late_rule_is_dropped_if_a_newer_ruleset_arrived():
    night = Night("s")
    night.rules_gen = 2
    night._late_rule(1, dict(RULE, id="OLD", priority=1))
    assert night.rules == []
    night._late_rule(2, dict(RULE, id="B", priority=2))
    night._late_rule(2, dict(RULE, id="A", priority=1))
    night._late_rule(2, dict(RULE, id="A", priority=1))  # no duplicates
    assert [r["id"] for r in night.rules] == ["A", "B"]
