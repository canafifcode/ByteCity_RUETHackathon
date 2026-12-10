"""Replay a practice night against a running service and grade it like the grader.

    python scripts/replay.py tests/nights/night0.json [BASE_URL]

Deliveries in an out-of-order wave are sent concurrently in the wave's order,
50 ms apart. Every graded field is compared: status / error, decision,
reason_codes, matched_rules, actions, balance_after and each value in facts.
A fresh session_id suffix is used on each run so reruns don't collide.
"""
import asyncio
import json
import sys
import time
import uuid

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")


def checks(expected_status, expected, status, body):
    """Return a list of (name, ok, want, got)."""
    out = [("status", status == expected_status, expected_status, status)]
    if expected_status != 200:
        out.append(("error", body.get("error") == expected.get("error"), expected.get("error"), body.get("error")))
        return out
    for k in GRADED:
        if k in expected or k == "decision":
            out.append((k, body.get(k) == expected.get(k), expected.get(k), body.get(k)))
    for k, v in (expected.get("facts") or {}).items():
        got = (body.get("facts") or {}).get(k, "<absent>")
        out.append((f"facts.{k}", got == v and type(got) is type(v), v, got))
    return out


async def replay(path: str, base: str, client: httpx.AsyncClient | None = None) -> tuple[int, int]:
    night = json.load(open(path, encoding="utf-8"))
    suffix = "-" + uuid.uuid4().hex[:8]
    waves = night.get("waves", [])
    own = client is None
    client = client or httpx.AsyncClient(base_url=base, timeout=15)

    async def send(d):
        ev = dict(d["event"], session_id=d["event"]["session_id"] + suffix)
        t0 = time.perf_counter()
        r = await client.post("/decide", content=json.dumps(ev))
        ms = (time.perf_counter() - t0) * 1000
        try:
            body = r.json()
        except ValueError:
            body = {}
        return d, r.status_code, body, ms

    # group consecutive deliveries by (wave, block)
    groups, cur, key = [], [], None
    for d in night["deliveries"]:
        k = (d["wave"], d.get("block")) if d["wave"] != "seq" else ("seq", id(d))
        if k != key and cur:
            groups.append(cur)
            cur = []
        cur.append(d)
        key = k
    if cur:
        groups.append(cur)

    results = []
    for g in groups:
        if g[0]["wave"] == "seq":
            results.append(await send(g[0]))
            continue
        order = waves[g[0].get("block", 0)].get("order") if waves else None
        by_seq = {d["event"]["seq"]: d for d in g}
        ordered = [by_seq[s] for s in order if s in by_seq] if order else g
        ordered += [d for d in g if d not in ordered]

        async def staggered(i, d):
            await asyncio.sleep(0.05 * i)
            return await send(d)
        results += await asyncio.gather(*(staggered(i, d) for i, d in enumerate(ordered)))

    passed = total = 0
    for d, status, body, ms in sorted(results, key=lambda x: x[0]["event"]["seq"]):
        cs = checks(d["status"], d["body"], status, body)
        bad = [c for c in cs if not c[1]]
        passed += len(cs) - len(bad)
        total += len(cs)
        ev = d["event"]
        print(f"{'PASS' if not bad else 'FAIL'} seq {ev['seq']:>3} {ev['type']:<16} {status} {ms:7.1f} ms")
        for name, _, want, got in bad:
            print(f"       {name}: want {want!r} got {got!r}")
    print(f"\n{passed}/{total} checks passed")
    if own:
        await client.aclose()
    return passed, total


if __name__ == "__main__":
    p, t = asyncio.run(replay(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000"))
    sys.exit(0 if p == t else 1)
