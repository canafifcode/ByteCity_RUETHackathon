"""Hit a running API (local or deployed) and print status + latency.

    python scripts/smoke.py https://your-app.onrender.com

Add the spec's public test cases to CASES at 6 PM so you can rerun them
against the live URL in seconds. Uses only the standard library."""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")

# (method, path, body or None, expected status)
CASES = [
    ("GET", "/health", None, 200),
    ("POST", "/decide", {"session_id": "smoke-none", "seq": 2, "type": "SESSION_END",
                         "ts": "2026-12-10T22:30:00+06:00", "received_at": "2026-12-10T22:30:00+06:00"}, 400),
    ("POST", "/decide", {"seq": 1}, 400),
]


def call(method, path, body):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    return status, raw, (time.perf_counter() - t) * 1000


fails = 0
for method, path, body, want in CASES:
    status, raw, ms = call(method, path, body)
    ok = status == want
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'} {method:6} {path:30} {status} (want {want}) "
          f"{ms:7.1f} ms  {raw[:120].decode(errors='replace')}")
print(f"\n{len(CASES) - fails}/{len(CASES)} passed")
sys.exit(1 if fails else 0)
