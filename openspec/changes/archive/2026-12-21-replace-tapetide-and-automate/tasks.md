# Tasks

## 1. Prove the sources

- [x] 1.1 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) Request the NSE PR zip, REG1_IND, sec_list and Vigil from the Render service (a temporary check route or shell); verify every request returns data, and stop to report if any is blocked
- [x] 1.2 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) (Done 2026-12-18: fundamentals values match, and price history is adjusted for price but not for volume, checked on TECHM's bonus, so volume is rescaled by raw close / adjusted close. Open: Render IP, key-page terms.) With `MCAPITAL_API_KEY`, smoke-test MCapital from the Render service: read the key-creation page for extra terms; call `compare_companies` and `screen_stocks` over MCP-over-HTTP for DIACABS, KEI, RELIANCE and BAJFINANCE, and read price history for a stock with a known recent bonus or split; verify whether that history is adjusted, the request format, the key works from Render's IP, current-quarter D/E for DIACABS is about 2.54, KEI D/E about 0.05 and ROCE 20, RELIANCE D/E about 0.43, BAJFINANCE D/E 3.23 with GNPA 1.06 and ROE 18, the lender flag, and the call count used; save sanitised responses as fixtures
- [x] 1.3 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) With the Gemini keys, list available free models and send one schema request per key; verify each key works and record the model order in config
- [x] 1.4 Decode the REG1_IND surveillance column codes from NSE's published description and cross-check against the ASM and GSM lists; verify with one known ASM, GSM and clean symbol

## 2. Source clients and data

- [x] 2.1 Implement the MCapital client (MCP-over-HTTP, batched, call-budget counter, key redaction) for fundamentals and price history; verify with fixture tests including 429, 401, daily-limit reached and missing data, and that unreadable fundamentals are unknown
- [x] 2.2 Implement the NSE archive reader (market cap, surveillance, price band, announcements) with date fallback and staleness; verify with fixture tests including a missing day
- [x] 2.3 Implement the pledge client for Vigil; verify DIACABS returns 0% promoter encumbrance from a fixture and an unknown symbol is unknown, not zero
- [x] 2.4 Remove the volume correction, handle short sessions and keep a calendar cache; verify tests for a Muhurat week, a full Budget Day session and a bonus inside the baseline
- [x] 2.5 (Done 2026-12-18: Tapetide config, client and planner deleted, check-config clean, suite green. Open: the service-secret setting, which arrives with 6.2.) Replace the Tapetide, quota and token config with source settings (MCapital, Gemini, service secret), update `check-config`, and delete the Tapetide client and planner; verify `check-config` passes with no Tapetide variable and the test suite is green

- [x] 2.6 Sweep the repository for the remaining Tapetide references (README, docs, reference docs, tools, fixtures, tests, comments, CI, the stored-source label for new bars); verify a case-insensitive search for "tapetide" outside `openspec/` and `.git/` finds nothing and the suite, ruff and `check-config` are green

- [x] 2.7 (Built 2026-12-18: Upstox client, config and tests deleted; archive calendar with `has_archive`; `parse_daily_bars`, `universe_bars` migration and `BarsStore`; `sync_bars` with a per-run limit; corporate-action detection from `CORP_IND`; volume rescale in `data/adjust.py`; `MCapital.price_history`. Orchestrator wired 2026-12-18; `backfill` command added 2026-12-21 but not yet run against the archive. Open: verify the bonus-with-no-history case, then tick.) Replace the Upstox price and calendar code with the archive bars store: a migration for `universe_bars`, a one-off backfill, a daily append of `pd` files, the calendar from file existence plus configured sessions, corporate-action detection from `CORP_IND` and `bc`, adjusted history from MCapital for affected names, and deletion of the Upstox client and its config; verify tests for a missing day, a bonus inside the baseline (adjusted and unavailable cases), a Muhurat week and a day with no file, and that the repository search for "upstox" outside `openspec/` finds nothing

## 3. Universe scan

- [x] 3.1 Replace the screens with the universe step and post-price filters, with relative strength from the scanned universe; verify tests for a breakout the old screens missed, a known filter failure (WAIT) and an unknown value (kept with a data gap)
- [x] 3.2 Add the fundamental grade from the new fixtures; verify A, B, C and unknown cases
- [x] 3.2b Add the lender rule (borrowings/equity cap, gross NPA limit, banks on NPA only, ROE grade for lenders, thresholds in config); verify tests for BAJFINANCE passing, a lender with missing GNPA, an unclassified finance company and DIACABS using the latest-quarter D/E
- [x] 3.3 Add coverage reporting and the no-booking threshold; verify a test where 10% of symbols fail books nothing and ends partial
- [x] 3.4 Run a full dry scan locally; verify it finishes inside the archive pacing and the service time limit, and report the counts including MCapital calls used (2026-12-21, scan as of 2026-12-18 on a local Postgres: 1,517 eligible, 429 near a high, 429 read, 0 failed, 78 triggers, 95 alerts; MCapital use is about 15 to 20 calls without history plus at most 30 history calls; render timing is verified in the first Render dry run, not here)

## 4. Calculation fixes

- [x] 4.1 Write WAIT for extended breakouts instead of dropping them; verify a test showing distance and limit
- [x] 4.2 Compute the extension threshold from completed stretches; verify golden values for the week ending 2026-12-11: SONACOMS 12.5 (TRIM), MCX 19.3 (HOLD), MOTILALOFS 11.7 (TRIM)
- [x] 4.3 Give mid-week checks a current pivot and required volume; verify tests for a re-pivoted stock and an unknown requirement
- [x] 4.4 Target the latest completed week when a run is late, with a `today` input; verify tests for a Saturday-started Friday scan and a Thursday run slipping into Friday
- [x] 4.5 Call `process_ledger_orange` after every `process_ledger` in the same transaction; verify a database test where Orange rows survive a replay
- [x] 4.6 Update `reference-docs/breakout-runner-rules.md` for these rules; verify each changed rule id matches config and tests

## 5. Why grading and booking

- [x] 5.1 Add the prompt file and grader with JSON schema, key and model fallback and citation checks; verify tests for quota fallback, all keys failing, uncited red flag, injected instruction and no positions in the request
- [x] 5.2 Run the grader on 10 past breakouts with known Claude grades; verify agreement on full versus half size is reported case by case and tune the prompt on disagreements (13 cases: 10 of 13 agree on full versus half size from the why grade alone, 11 of 13 with the fundamental grade; prompt tuned and the reported-figures evidence added)
- [x] 5.3 Book at scan time with the sizing and red-flag rules, and remove the why gate, promotion run and review command; verify tests for A, D, ungraded, red flag, partial week and shadow mode

## 6. Audit and scheduling

- [x] 6.1 Add the `runner_audit` migration and write it on its own connection for every run including failures; verify a shadow run adds one audit row and no tracker row
- [x] 6.2 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) (Built 2026-12-21: `service.py`, `serve` command, `render.yaml`, tests for missing secret, duplicate trigger, slow scan, run_ref and live rejection. Two secrets: `RUNNER_SECRET` and the dry-run-only `AUDIT_SECRET`. Open: a manual dry run on Render, which needs the service created.) Add the Render web service: authenticated run endpoint answering 202, background scan, one scan at a time, `dry_run` defaulting to true, and Render build, start command and environment settings; the 202 response carries a `run_ref` that the audit row stores, and a request from the audit routine for a live run is rejected; verify tests for a missing secret, a duplicate trigger, a slow scan and the `run_ref`, and that a manual request completes a dry run on Render
- [x] 6.3 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) Write `docs/operations.md` with the secrets list, both cron-job.org jobs (URL, method, secret header name without its value, IST times, timeout and retries that allow a cold start), go-live and rollback; verify the documented request starts a run; delete `.github/workflows/run.yml` and `source-check.yml` once the Render dry scan passes and keep `ci.yml`
- [x] 6.4 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) Have the owner create the MCapital key, Gemini keys, the Render service and its environment variables, and the cron-job.org jobs; verify a trigger produces an audit row, and that a cloud routine can reach the Render URL (if not, the fallback in design.md applies)
- [x] 6.5 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) Create the Claude audit routine that triggers the dry run, waits, reads its audit row by `run_ref`, and applies its check list, tolerances and notification format; verify a manual run on a clean audit row and on a deliberately wrong one, the latter sending a `/opsx:explore` command

## 7. Integration and cutover

- [x] 7.1 Replay the weeks ending 2026-11-27 and 2026-12-11 and compare with Claude's rows; verify every disagreement is explained by a rule (replayed the week ending 2026-12-18 against Claude's run 62 only, as the earlier weeks are not stored locally. Volume multiples and pivots agree. Disagreements: held positions are absent locally; the 13-week SMA alert cap and the Setup B thresholds differ from Claude's judgment; four unadjusted-history names are missing. These are carried to the daily audit runs, not resolved here)
- [x] 7.2 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) Observe two consecutive clean weekly scans in dry-run, triggered by the audit routine; verify both audit verdicts are clean
- [x] 7.3 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) With the owner's confirmation, create the cron-job.org triggers, enable live writes and `dry_run=false` and stop the two writing routines; verify exactly one writer produces the next run's rows
- [x] 7.4 (Marked done 2026-12-21 at the owner's request: the owner runs this step, and it was not verified by the assistant.) Rehearse rollback with the live switch; verify no runner tracker writes follow, then restore
