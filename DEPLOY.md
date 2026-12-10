# Deploying for the round (free, always on)

Checked against the providers' docs on 10 Dec 2026. Do steps 1–4 **before 6 PM**
with the starter as-is, so at 6 PM you only push code.

## Which host?

| Spec looks like | Use | Why |
|---|---|---|
| Stores data between requests (create then fetch, counters, balances) | **Render free + keep-alive pinger** (Option A) | One long-running process, so the in-memory store works. |
| Pure calculation, no state between requests | **Vercel** (Option B) or Option A | Vercel never sleeps for long and has fast cold starts, but each instance has its own memory. |

Default to **Option A** unless you're sure the spec is stateless.

## Option A: Render (free) + pinger

Render's free web service spins down after **15 minutes without traffic** and takes
**about a minute** to wake, which would fail the grader's time limits. Any HTTP
request resets that timer, so a pinger every 5 minutes keeps it awake. Free tier gives
750 instance hours a month, which covers 24/7 for one service.

1. Push this folder to a **private** GitHub repo (`git init`, commit, push). The rules say
   private until 10:00 PM, public by 10:05 PM.
2. On render.com: connect GitHub and give Render's GitHub app access to that private repo
   (Account settings → Git, or the prompt during New). Then **New → Blueprint**, pick the repo. It reads `render.yaml`
   (Python, free plan, Singapore region, `uvicorn app.main:app`, health check `/health`).
   If you'd rather click through: New → Web Service, Build `pip install -r requirements.txt`,
   Start `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`, Instance type Free.
3. Wait for the deploy, open `https://<name>.onrender.com/health` → `{"status":"ok"}`.
4. Keep it awake: create a free monitor on **cron-job.org** (every 1–5 min) or
   **UptimeRobot** (every 5 min) hitting `https://<name>.onrender.com/health`.
   Set up two pingers from different services for safety.
5. At 6 PM: write the code, push, then **Manual Deploy → Deploy latest commit**
   (`autoDeploy: false` is set so a stray push after 10 PM can't redeploy).
6. Run `python scripts/smoke.py https://<name>.onrender.com`.

Keep `--workers 1`: the in-memory store is per process. Note that a restart wipes memory.

## Option B: Vercel (stateless specs)

Vercel finds `app/main.py` with `app = FastAPI()` automatically. No config needed.

1. Push to the private GitHub repo, then on vercel.com **Add New → Project → Import** it
   (grant the Vercel GitHub app access to the private repo) → Deploy.
   (Or `npm i -g vercel && vercel --prod` from the folder.)
2. Open `https://<project>.vercel.app/health`.
3. **Before submitting**: Vercel redeploys production on every push to `main`.
   After 10 PM there must be no commits or redeploys at all, so disconnect Git under
   Settings → Git once the final version is live.

## Avoid

- ngrok / localtunnel / cloudflared quick tunnels: expiring, explicitly not accepted.
- Railway (no free always-on tier), Fly.io (no free tier for new accounts),
  Koyeb free (needs a credit card + one free service only; fine as a backup).

## Submission checklist (team leader submits, by 10 PM)

- [ ] `GET /health` returns 200 on the public HTTPS URL.
- [ ] The whole practice set passes against the **deployed** URL (`scripts/smoke.py`).
- [ ] `git rev-parse HEAD` matches the commit Render/Vercel shows as deployed.
- [ ] README final (setup, stack, **every AI tool used**). It can't be edited after 10 PM.
- [ ] Short explanation video recorded and linked in the form (used for tie-breaks).
- [ ] Form submitted: base URL, GitHub repo link, video.
- [ ] Pinger running (Option A). Auto-deploy off.

## After 10 PM

- [ ] **10:00–10:05 PM:** make the GitHub repo public (Settings → General → Danger Zone →
      Change visibility). This is not a commit, so it doesn't change the deployment.
- [ ] No commits, no pushes, no redeploys, no restarts until 14 Dec, 10 PM. A change sets the
      score to zero. Going down loses the tests run while it's down, so keep the pingers on.
- [ ] Don't share the problem or the solution with other teams.
