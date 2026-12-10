# 6 PM playbook (read this first)

1. **Read every document in the problem pack**, not just the spec. **Read the whole spec once.** List every endpoint, status code, field name, and error
   format. Note: is there state between requests? (decides Render vs Vercel, see DEPLOY.md)
2. **`app/errors.py`**: make `error_body()` produce the spec's exact error JSON.
   Set `VALIDATION_STATUS` (400 or 422). Rename codes in `DEFAULT_CODES` if the spec has codes.
3. **`app/main.py`**: match the `/health` body if the spec defines one.
4. **Per resource**: copy `app/routers/items.py`, rename, write the models with exact field
   names, register in `main.py`. Delete `items.py` and its tests when done.
5. **Load the practice set (it has expected answers)** into `tests/` and `scripts/smoke.py`
   CASES. Check response bodies, not just status codes.
6. Push and deploy by **~8:30 PM**, then run smoke against the live URL. Use the rest of the
   time on edge cases (hidden tests).
7. Fill README, make the last commit, note the hash. Record the short explanation video
   while one person is still checking edge cases. Team leader submits **before 9:45 PM**.
8. **10:00–10:05 PM:** make the repo public. Then no commits or redeploys until 14 Dec, 10 PM.
   Everyone on the team must be able to explain the code.

## Edge cases the hidden tests usually hit

- Missing body, malformed JSON, body is an array/string instead of an object
- Missing required field, null in required field, empty string, whitespace-only string
- Wrong types: `"10"` for a number, `1` / `"true"` for a boolean, float for an int
- Zero, negative, huge numbers; decimal rounding (use `Decimal`, check the rounding rule)
- Unknown id → 404; duplicate → 409; wrong method → 405; unknown route → 404 JSON
- Ids as non-numeric strings when ints are expected (`/items/abc`)
- Query params: missing, invalid, out of range; pagination past the end (empty list, not 404)
- Trailing slash (`/items/` already handled), case sensitivity of enums
- Field names: exact case (`createdAt` vs `created_at`), integers coming out as `1.0`
  (use `int` types, not `float`, where the spec shows integers)
- Response time: keep handlers O(n) or better, no sleeps, no external calls

## Gotchas in this starter

- **Strict mode is on**: `"10"` is rejected for an int field. If the spec says to accept
  numeric strings, set `strict=False` on that model.
- `extra="ignore"`: unknown fields are silently dropped. Switch to `"forbid"` if the
  spec wants a 400 for them.
- `price: float` returns `1.0` for input `1`. Use `int` or `Decimal` + `money_out()` to match the spec.
- `POST /__reset` wipes data. Remove it before submitting unless the spec needs it.
