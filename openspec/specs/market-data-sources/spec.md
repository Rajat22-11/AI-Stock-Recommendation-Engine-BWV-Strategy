# market-data-sources Specification

## Purpose
Defines which free sources supply market, fundamental and surveillance data to the runner, and how missing or stale data is treated.

## Requirements

### Requirement: Free sources only
The runner SHALL obtain all data from free or free-tier sources and SHALL NOT call Tapetide.

#### Scenario: Run without Tapetide tokens
- **WHEN** a run starts with no Tapetide variable set
- **THEN** the run completes using the configured replacement sources

### Requirement: No Tapetide in the repository
No source file, test, configuration key, document, tool, fixture or workflow in the repository SHALL refer to Tapetide, other than OpenSpec change history and database rows written before the change.

#### Scenario: Repository search
- **WHEN** the repository is searched for "tapetide" ignoring case, excluding `openspec/` and `.git/`
- **THEN** nothing is found

#### Scenario: Old stored rows
- **WHEN** price bars written before the change are read
- **THEN** their source label is unchanged and they are used as before

### Requirement: Daily bars from the exchange archive
The runner SHALL read daily price and volume for every eligible stock from the exchange's daily archive files, keep them in a database table so each run downloads only missing days, and SHALL NOT use Upstox.

#### Scenario: Missing day
- **WHEN** the table lacks a trading day that has an archive file
- **THEN** that day is downloaded and appended before evaluation

#### Scenario: Day with no file
- **WHEN** no archive file exists for a weekday
- **THEN** it is treated as a non-trading day, unless config lists it as a session

### Requirement: Unadjusted prices are not compared across corporate actions
Archive prices are not adjusted for splits or bonuses. A stock with a corporate action inside its 52-week or 20-week volume window SHALL be evaluated on adjusted history from the fundamentals source, with each volume before the ex-date multiplied by the ratio of the archive's close to the adjusted close of the same day (the source adjusts prices but not volumes), and if that is unavailable SHALL be flagged as a data-quality gap and booked at half size.

#### Scenario: Bonus inside the volume baseline
- **WHEN** a stock had a 1:1 bonus during its 20-week baseline
- **THEN** it is evaluated on adjusted history, or flagged and booked at half size, and never compared on raw volumes

#### Scenario: Volume rescaled for a bonus
- **WHEN** the adjusted close is half the archive close on a day before a 1:1 bonus
- **THEN** that day's volume is doubled before it enters the baseline

#### Scenario: Adjusted history unavailable
- **WHEN** the history source fails for such a stock
- **THEN** the signal carries a data gap naming the corporate action

### Requirement: Calendar from the archive
The runner SHALL treat a day as a trading day when its archive file exists or config lists it as a session, SHALL take short sessions from config, and SHALL, when the archive cannot be reached, keep the answers already cached and treat the days not yet known as sessions, noting this in the run.

#### Scenario: Archive unreachable
- **WHEN** the archive host fails and a cached calendar exists
- **THEN** the run uses the cache and records a note

### Requirement: Surveillance and price band flags
The runner SHALL flag ASM, GSM, ESM and price band status from the latest NSE daily files, and SHALL report the status as unknown when no file is recent enough.

#### Scenario: Stale file
- **WHEN** the newest surveillance file is older than the configured maximum age
- **THEN** surveillance is recorded as unknown, not as clear

### Requirement: Promoter pledge
Promoter pledge SHALL be measured as encumbered shares as a percentage of promoter holding, for the latest filed quarter.

#### Scenario: Pledge source unavailable
- **WHEN** the pledge source fails or lacks a symbol
- **THEN** pledge is recorded as unknown and the run continues

### Requirement: Fundamentals source order
Company fundamentals (debt to equity, return ratios, growth, promoter holding, and gross and net NPA for lenders) SHALL come from MCapital for the latest reported quarter, and SHALL otherwise be unknown.

#### Scenario: Primary source answers
- **WHEN** MCapital returns fundamentals for DIACABS
- **THEN** debt to equity is taken from the latest quarter's balance sheet, not the last annual one

#### Scenario: Source fails
- **WHEN** MCapital is unreachable, rejects the key or reaches its daily call limit
- **THEN** the fields are unknown with a data gap and the run continues

#### Scenario: Daily call budget
- **WHEN** a run needs fundamentals for many names
- **THEN** requests are batched so a run stays well inside the configured daily call limit

### Requirement: Unknown is not failure
A missing fundamental, pledge or surveillance value SHALL NOT remove a candidate; it SHALL be recorded as a data gap on the signal.

#### Scenario: Debt to equity missing
- **WHEN** debt to equity cannot be read for a triggered stock
- **THEN** the signal is written with a data gap naming it

### Requirement: Secrets stay private
Tokens SHALL be referenced by environment variable name and SHALL NOT appear in logs, run records, artifacts or audit reports.

#### Scenario: Authentication error
- **WHEN** a source rejects a token
- **THEN** the logged error names the variable and contains no part of its value
