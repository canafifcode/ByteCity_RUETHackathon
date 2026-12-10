import json
import logging
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .night import Night
from .validate import Invalid, check_accounts, check_envelope, check_fields

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="Night Watch", version="1.0.0")

sessions: dict[str, Night] = {}
last_seen: dict[str, float] = {}
IDLE_EVICT_S = 6 * 3600


def err(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


@app.exception_handler(StarletteHTTPException)
async def _http_error(_: Request, exc: StarletteHTTPException):
    return JSONResponse({"error": "NOT_FOUND" if exc.status_code == 404 else "METHOD_NOT_ALLOWED"},
                        status_code=exc.status_code)


@app.get("/health")
@app.head("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def root():
    return {"status": "ok"}


def _reject_constant(name):
    raise ValueError(name)


def _evict_idle(now: float) -> None:
    for sid in [s for s, ts in last_seen.items() if now - ts > IDLE_EVICT_S]:
        if not sessions[sid].pending:
            sessions.pop(sid, None)
            last_seen.pop(sid, None)


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        return err(400, "MALFORMED_JSON")
    try:
        check_envelope(ev)
        night = sessions.get(ev["session_id"])
        if night is None and ev["type"] != "SESSION_START":
            raise Invalid("UNKNOWN_SESSION")
        check_fields(ev)
        if night is not None and night.accounts:
            check_accounts(ev, night.accounts)
    except Invalid as e:
        return err(e.status, e.code)

    now = time.monotonic()
    if night is None:
        _evict_idle(now)
        night = Night(ev["session_id"])
        sessions[ev["session_id"]] = night
    last_seen[ev["session_id"]] = now
    status, body = await night.submit(ev)
    return JSONResponse(body, status_code=status)
