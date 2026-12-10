# Night Watch: real-time fraud rule engine

Our entry for the RUET CSE Fest 2K27 AI Hackathon, Mission 01 (online preliminary).
The service receives every event of a simulated banking night on `POST /decide`. It
puts the events back in order, keeps each night's ledger, turns the risk desk's spoken
English rules into exact rules, and answers each event with a decision.

**Base URL:** `(https://night-watch-9lqk.onrender.com/)`
**Endpoints:** `GET /health` returns `{"status":"ok"}`. `POST /decide` takes one event and returns one response.

## Tech stack

- Python 3.12, FastAPI and Uvicorn (one worker, asyncio)
- State is kept in memory, per `session_id`
- Rule compiler: Google Gemini (`gemini-3.5-flash-lite` first, with fallbacks) via the `google-genai` SDK; Claude via
  the Anthropic SDK is supported as an alternative
- Hosting: Render free web service (Singapore), kept awake by an external pinger
- Tests: pytest and httpx (ASGI transport)

## How it works

| File | What it does |
|---|---|
| [app/main.py](app/main.py) | HTTP layer: parses JSON, runs validation, routes each event to its night |
| [app/validate.py](app/validate.py) | Request schema checks; returns error codes `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT` |
| [app/night.py](app/night.py) | One night: ordering, duplicates, stale events, ledger, holds, freezes, verdicts, and the 7-step decision pipeline |
| [app/features.py](app/features.py) | Every built-in fact and feature from the keyword table, computed from the night's history |
| [app/rules.py](app/rules.py) | Evaluates compiled conditions with the spec's strict types and missing-value rules |
| [app/parser.py](app/parser.py) | Strict local parser for the desk's rule wording; declines anything it does not fully understand |
| [app/compiler.py](app/compiler.py) | Compiles each English rule text into the JSON rule language: cache, local parser, then an LLM (Gemini) |

**Ordering.** Each night has one runner task that applies events strictly in `seq` order.
A request waits until its own seq's turn comes. If the next seq is missing while later
events wait, the runner gives the slot up after `gap_timeout_ms`. A late copy of a
given-up event gets `409 STALE_SEQ`. A duplicate gets the first response again. A
different payload for a seq we already have gets `409 PAYLOAD_MISMATCH`. Duplicates are
compared on everything except `received_at`, which only describes delivery. Because
events are applied one at a time, a rush of requests on one account can't overdraw it.

**Rules.** Each enabled rule's text is first read by a strict local parser (`app/parser.py`) that
understands the desk's published wording conventions. If it does not fully understand a text, the text goes
to an LLM (Gemini, with several models and keys as fallbacks). The prompt contains the rule language, the
desk's conventions (Rule Language §1.7) and the full keyword table, and the answer is shape-checked before
use. Results are cached by exact text, and all rules in a ruleset compile in parallel. Compiling starts as
soon as a `RULES_UPDATE` arrives, even out of order. A rule that cannot be compiled in time is left out
(it never matches) and keeps compiling in the background, joining the night when ready; the event is still
ACKed. Evaluation is fully deterministic, so the model only translates the English and never makes decisions.

**Decisions.** Matched rules are evaluated in (priority, id) order, and a matching stop
rule ends evaluation. The final decision is the most severe one among the matched rules
(DECLINE > HOLD > APPROVE), as confirmed by the organizers. The reason codes are the reasons of
only those matched rules whose decision is the winning one, in order, without duplicates. With no match, the ruleset's default applies. Then come hold
capacity (per Dhaka clock hour), freeze, and the money effect, as in Problem Statement §10.2.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
# put GEMINI_API_KEY=... in .env (gitignored), or set it in the environment
uvicorn app.main:app --port 8000
```

```bash
pytest -q                                                       # unit + Night 0 tests (no API calls)
python scripts/replay.py tests/nights/night0.json http://127.0.0.1:8000
python scripts/compile_check.py                                 # compiler accuracy and latency (uses the API)
```

Deploy settings are in [render.yaml](render.yaml). Set `GEMINI_API_KEY` in the Render
dashboard. Optional settings: `GEMINI_MODELS` (comma-separated fallback chain, default
`gemini-3.5-flash-lite,gemini-2.5-flash,gemini-3.8-flash,...`; a model that is rate limited
or overloaded is skipped for a while), `GEMINI_THINKING` (default `LOW`), `COMPILE_BUDGET_S` (default `6.8`). To use Claude
instead, set `ANTHROPIC_API_KEY` and `LLM_PROVIDER=claude`.

## AI tools used

- **Claude Code (Claude Opus 5.5):** generated the project starter before the round,
  then helped design and write the service, the tests and the replay tool during the round.
- **Google Gemini through the Gemini API**, at runtime: translates the desk's
  English rule texts into compiled rules.

Every team member reviewed the code and can explain it.

## Team

- <!-- names -->
