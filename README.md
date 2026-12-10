# <Project name> API

Implementation of the RUET Datathon preliminary round API specification.

**Live URL:** https://<your-app>.onrender.com  
**Health check:** `GET /health` → `200 {"status": "ok"}`  
**Interactive docs:** `/docs`

## Endpoints

| Method | Path | Description | Success | Errors |
|---|---|---|---|---|
| GET | /health | Liveness check | 200 | – |
| <!-- fill from spec --> | | | | |

## Tech stack

- **Language:** Python 3.12
- **Framework:** FastAPI + Uvicorn (ASGI)
- **Validation:** Pydantic v2 (strict mode)
- **Storage:** In-memory, thread-safe <!-- or: PostgreSQL / SQLite / ... -->
- **Hosting:** Render (free web service, Singapore region) <!-- or Vercel -->
- **Tests:** pytest + FastAPI TestClient

## Project layout

```
app/
  main.py          app setup, /health, router registration
  errors.py        single place that builds every error response
  validation.py    strict models and input helpers
  store.py         in-memory data store
  routers/         one file per resource
tests/             pytest suite
scripts/smoke.py   runs test cases against a live URL with latency
```

## Setup (local)

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

Run tests:

```bash
pytest -q
python scripts/smoke.py http://127.0.0.1:8000
```

## Deployment

See [DEPLOY.md](DEPLOY.md). Start command:

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

## Error format

All errors return JSON:

```json
{ "error": { "code": "VALIDATION_ERROR", "message": "..." } }
```
<!-- replace with the spec's exact format -->

## Design notes / assumptions

- <!-- e.g. rounding rule, id format, how ties/edge cases are handled -->

## AI tools used

- **Claude (Anthropic)**: generated the initial project starter (error handling,
  validation helpers, deployment config) before the round, and <!-- describe how
  you used it during the round, e.g. reviewing edge cases, writing tests -->.
- <!-- any other tools, e.g. GitHub Copilot, ChatGPT -->

All code was reviewed, tested and understood by the team.

## Team

- <!-- names -->
