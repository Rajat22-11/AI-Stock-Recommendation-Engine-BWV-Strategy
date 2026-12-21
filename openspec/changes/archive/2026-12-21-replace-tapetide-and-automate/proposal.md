# Proposal

## Why

The runner is down: Tapetide's Free plan no longer includes the REST API, so every run that needs data fails. Dry runs on free replacement data also showed places where the runner differs from the strategy skill or from the Claude routine it is meant to replace.

## What Changes

- **BREAKING** Remove Tapetide. Use NSE daily archive files (daily prices for every stock, market cap, corporate-action flags, surveillance flags, price bands, announcements), MCapital (fundamentals and adjusted price history for shortlisted names, personal API key, free tier), the Vigil API (promoter pledge) and Gemini (why grade). Free tiers only.
- Scan every NSE stock above ₹1,000 crore market cap instead of two pre-screens; apply the fundamental filters afterwards.
- **BREAKING** Remove every Tapetide reference from the repository: client, config, token pool, quota, tests, docs, reference docs, tools, fixtures and CI. Stored database rows and OpenSpec history keep their wording.
- **BREAKING** Grade the "why" at scan time with Gemini (up to three keys, fallback) and book qualifying entries into the paper book automatically. The 48-hour review wait and the Sunday promotion run are removed.
- Calculation fixes: exclude the short Muhurat session from weekly volume; record extended breakouts as WAIT; measure the overextension trim on completed stretches only; give mid-week check-ins a current pivot and required volume; keep Orange-strategy positions intact when the ledger is replayed.
- **BREAKING** Run the scan as a Render free web service triggered by the Claude audit routine in dry-run during observation and by cron-job.org (IST) from go-live, instead of GitHub Actions on a GitHub cron, and make the scan target the latest completed week even when a run is late.
- Apply a lender rule to the debt-to-equity gate so NBFCs and banks are judged on borrowings/equity, gross NPA and ROE instead of D/E below 3 and ROCE.
- Have a Claude routine check every run, report anything off with a ready `/opsx:explore` command, and replace the two writing routines at go-live.

## Capabilities

`openspec/specs/` is empty and the earlier change `breakout-runner` is not archived, so everything here is a new capability. `design.md` lists which earlier requirements these replace.

### New Capabilities
- `market-data-sources`: where prices, calendar, market cap, flags, fundamentals and pledge come from, and what happens when a source is missing.
- `universe-scan`: whole-universe candidate selection and filtering.
- `signal-calculations`: the corrected volume, extension, mid-week and late-run rules.
- `why-grading`: Gemini grading of candidates from filed announcements.
- `auto-booking`: how verdicts reach the paper ledger without human review.
- `external-scheduling`: cron-job.org triggers and run selection.
- `run-audit`: per-run audit record, independent check, notification and go-live gate.

### Modified Capabilities
<!-- None: openspec/specs is empty. -->

## Impact

- Docs and tooling: `README.md`, `docs/`, `reference-docs/`, `tools/smoke_rest.py`, `fixtures/rest_smoke.json`.
- Code: `client/` (replaced), `data/`, `intake/screens.py`, `indicators/weekly.py`, `indicators/rs.py`, `rules/`, `writer/why.py`, `orchestrator.py`, `cli.py`, `config/`, tests.
- Config and CI: `config/breakout.config.yaml`; a small HTTP service module and Render settings; `.github/workflows/run.yml` and `source-check.yml` are removed, `ci.yml` stays.
- Database (Supabase `moqyzjrnqzqzrxiuqyuf`): two new tables, the run audit and the universe daily bars; no change to tracker tables.
- Secrets, set as Render environment variables: `MCAPITAL_API_KEY`, `GEMINI_API_KEY_1..3`, a service secret that cron-job.org sends as a header, `SUPABASE_DB_URL`. Upstox is not used anywhere. The Tapetide tokens are removed and no GitHub token is needed.
- Claude routines: a new audit routine; the Friday and Tuesday routines stop writing at go-live.
- Risks accepted: NSE's website terms prohibit automated collection; Vigil is run by one individual; MCapital's free tier is 100 tool calls a day; the Render free tier sleeps when idle.
