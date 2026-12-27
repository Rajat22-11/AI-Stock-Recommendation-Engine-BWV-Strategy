# Operating the runner

## Where it runs now: GitHub Actions

NSE's archive answers HTTP 403 to Render's IP addresses (a test run on Render failed on every archive download) but answers GitHub-hosted runners normally, so the scan runs as the `run` workflow in GitHub Actions. The Render service below stays as an optional manual trigger and is not used by the schedule.

- **Schedule:** `47 14 * * 1-6` UTC, 20:17 IST Monday to Saturday. GitHub starts scheduled runs late, so allow up to an hour; the Claude audit routine reads the result about two hours after the scheduled time. The runner picks the mode for the day and does nothing on days without one.
- **Dry by default:** a scheduled run is a dry run. It writes only `universe_bars` and `runner_audit`. To go live, set the repository variable `LIVE_WRITES` to `true` and set `shadow.live_writes` to true in the config; both are required.
- **Manual run:** Actions, `run`, Run workflow. The dry-run box is ticked by default.
- **Result:** every run writes a `runner_audit` row whose `run_ref` is the GitHub run id, and uploads the would-be rows as the `rows` artifact.
- **Secrets** (Settings, Secrets and variables, Actions): `MCAPITAL_API_KEY`, `MCAPITAL_API_KEY_2`, `GEMINI_API_KEY_1`, `GEMINI_API_KEY_2`, optionally `GEMINI_API_KEY_3`, and `SUPABASE_POOLER_URL` (or `SUPABASE_DB_URL`).
- GitHub pauses scheduled workflows in a repository with no activity for 60 days; re-enable the workflow if that happens.

## Architecture of the Render service

```
cron-job.org / Claude audit routine  --POST /run-->  Render free web service  --> Supabase
                                                      (python -m breakout_runner.cli serve)
```

The service has no scheduler of its own. A valid request answers 202 with a `run_ref` and runs the scan in a background thread; one scan runs at a time. The outcome is written to the `runner_audit` table under that `run_ref`.

## Secrets

Set these as environment variables on the Render service (see `render.yaml`) and, for local runs, in `.env`. No value ever goes in the repository.

| Variable | Used for |
|---|---|
| `RUNNER_SECRET` | The `X-Runner-Secret` header for cron-job.org and the owner. May start live runs |
| `AUDIT_SECRET` | The same header for the Claude audit routine. Can only start dry runs |
| `SUPABASE_DB_URL` | Postgres session-pooler URL for the tracker, `universe_bars` and `runner_audit` |
| `MCAPITAL_API_KEY` | Fundamentals and adjusted price history |
| `MCAPITAL_API_KEY_2` | Fallback MCapital key, used when the first is spent or rejected |
| `GEMINI_API_KEY_1` to `_3` | Why-grading, one key per Google project |

## The request

```
POST https://<your-service>.onrender.com/run?mode=auto&dry_run=true
Header: X-Runner-Secret: <RUNNER_SECRET or AUDIT_SECRET>
```

| Query | Values | Default |
|---|---|---|
| `mode` | `auto`, `weekly_scan`, `midweek_checkin`, `sweep` | `auto` |
| `dry_run` | `true`, `false` | `true` |
| `today` | `YYYY-MM-DD`, to re-run a date | the IST date |

| Answer | Meaning |
|---|---|
| 202 and `{"run_ref": ...}` | The scan started. Read its audit row by `run_ref` |
| 401 | Missing or wrong secret |
| 403 | The audit secret asked for `dry_run=false` |
| 409 | A scan is already running; none was started |
| 503 | `RUNNER_SECRET` is not set on the service |

`GET /health` answers 200 without a secret.

## What runs when

All times are IST. The calendar decides what each trigger does: a full scan, a check-in or nothing.

| When | Request | Notes |
|---|---|---|
| Weekdays 19:20 | `GET /health` | Wakes the free instance; it sleeps after about 15 minutes idle and needs about a minute to start |
| Weekdays 19:30 | `POST /run?mode=auto&dry_run=false` | The scan reads the NSE archive, then MCapital and Vigil for the labelled names only |
| Saturday 15:00 | `POST /run?mode=sweep&dry_run=false` | Late sweep: only symbols whose bar was missing on Friday |

Set each cron-job.org job to a 60 second timeout and 3 retries, 2 minutes apart. A retry that finds a scan running gets 409, which is harmless.

During the observation phase none of these jobs exist. The Claude audit routine sends the dry-run request with `AUDIT_SECRET`, waits, and reads the `runner_audit` row for the returned `run_ref`.

## Running by hand

```bash
python -m breakout_runner.cli run --dry-run                     # today's mode; rows go to out/
python -m breakout_runner.cli run --dry-run --mode weekly_scan  # force a mode
python -m breakout_runner.cli run --dry-run --today 2026-11-06  # a specific date
```

Without `SUPABASE_DB_URL` a dry run still evaluates the screens, but sees no positions.

Render's free instances have no IPv6 either, so `SUPABASE_DB_URL` must be the Supabase **session pooler** string (`postgres.<project-ref>@aws-0-<region>.pooler.supabase.com:5432`), not the direct `db.<ref>.supabase.co` host.

The first run needs the stored bars. Fill them once with `python -m breakout_runner.cli backfill`; it writes only the `universe_bars` table and takes about ten minutes. Later runs append each day.

## Going live and rolling back

`shadow.live_writes` in `config/breakout.config.yaml` is the single switch.

- **Off (default):** the database session is read-only, and rows go to `out/`.
- **On:** the runner writes signals, bars and reviews, and calls `process_ledger`.

To go live, set it to `true`, create the cron-job.org jobs above with `dry_run=false`, and disable both Claude triggers in the same step, so one writer produces each run's rows.

To roll back, set it to `false` and re-enable the Claude triggers. No data repair is needed: signals are append-only.

## Rotating a key

1. Create the new key at the provider (MCapital or Google AI Studio).
2. Update the host's environment variable (`MCAPITAL_API_KEY`, `MCAPITAL_API_KEY_2` or `GEMINI_API_KEY_n`) and your local `.env`.
3. Run `python -m breakout_runner.cli check-config` to confirm each variable is set.

## How entries are booked

A breakout on a completed week is graded from the company's recent NSE announcements and written final in the same run; nothing waits for a person. Grade A or B books at full size; C, D, ungraded or an unverified fundamental filter at half. A red flag that cites a filing makes it `NO_GO`. A booked entry is never replaced by a rerun.

Grading needs `GEMINI_API_KEY_1` to `_3`, each from a separate Google project. With no working key, entries book at half size and the run notes say why.

## Comparing with Claude

```bash
python -m breakout_runner.cli compare --rows out/rows-weekly_scan-2026-11-06.json --claude claude.json
```

`claude.json` is a list of Claude's `signals` rows for the same date. The report lists each disagreement with the rule that decided the runner's verdict.

## When something fails

A failed or partial run shows in `runs.status` and `runs.summary` in the paper-pnl UI, and has a `runner_audit` row with its status. The audit routine reads that row.

| Summary says | What to do |
|---|---|
| `ledger mirror differs` | The YAML and the database `config` table disagree. Fix the YAML, or run `sync-ledger --confirm`, which rewrites paper history |
| `Coverage ... below ...%` | Too few near-high names had bars read. No entry was booked. Check the NSE archive and MCapital, then rerun; the rerun is idempotent |
| `stored close differs` | The stored bar and the fresh bar disagree, often after a split. Check the symbol |
| `Add to universe.exclude_symbols` | A new InvIT or REIT appeared. Add it to the config |
