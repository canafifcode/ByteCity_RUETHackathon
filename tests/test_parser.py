"""The local parser must agree with the published compiled forms and defer to the LLM when unsure."""
from app import compiler
from app.parser import parse_rule


def test_parser_matches_published_night0_rules():
    for text, expected in compiler._SEED.items():
        assert parse_rule(text) == expected, text


def test_parser_variants():
    t = ('Approve it with no fraud reason and keep checking the rest when the customer is elderly and the memo '
         'contains any of these, ignoring case: "cash", "Loan".')
    got = parse_rule(t)
    assert got["decision"] == "APPROVE" and got["reason"] == "NONE" and got["stop"] is False and got["freeze"] is False
    assert got["when"] == {"all": [
        {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
        {"fact": "event.memo", "op": "contains_any", "value": ["cash", "Loan"]}]}
    t = ("If it is not the case that either the amount is at least 5000 Taka or the transfer was sent by RTGS, "
         "hold it for the analysts as mule activity, and don't check any further rules.")
    assert parse_rule(t)["when"] == {"not": {"any": [{"fact": "event.amount", "op": "gte", "value": 5000},
                                                     {"fact": "event.rail", "op": "eq", "value": "RTGS"}]}}


def test_parser_declines_what_it_does_not_understand():
    assert parse_rule("Hold it as mule activity when the risk score is above 80, and keep checking the rest.") is None
    assert parse_rule("gibberish") is None


def test_compile_text_uses_parser_without_llm(monkeypatch):
    import asyncio
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(compiler, "_cache", {})
    text = ("If the customer's SIM was swapped 30 minutes ago or less, hold it for the analysts as an account "
            "takeover, and keep checking the rest.")
    rule = asyncio.run(compiler.compile_text(text))
    assert rule["when"] == {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 30}
    assert rule["decision"] == "HOLD"
