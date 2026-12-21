# run-audit Specification

## Purpose
Has every run recorded and independently checked by a Claude routine, with the owner told about anything wrong before and after go-live.

## Requirements

### Requirement: Audit record for every run
Every run, shadow or live, SHALL store an audit record with its mode, data date, coverage, verdicts with their measured numbers, data gaps and errors.

#### Scenario: Failed run
- **WHEN** a run fails part way
- **THEN** an audit record with the failure is stored

### Requirement: Independent check of each run
A Claude routine SHALL check each expected run against independent data: every entry and exit-type verdict, and a sample of the others.

#### Scenario: Number disagrees
- **WHEN** a recomputed pivot, volume multiple or SMA distance differs beyond the configured tolerance
- **THEN** the run is marked not clean with both values

#### Scenario: Run missing
- **WHEN** the routine triggered a run and no audit record with its `run_ref` appears within the wait limit
- **THEN** it reports the run as missing and points to the service log, and it may trigger once more

#### Scenario: Routine finds its own run
- **WHEN** the routine has triggered a dry run
- **THEN** it reads the audit record with that run's `run_ref`, checks it and records its verdict on that record

### Requirement: Actionable notification
For a run that is not clean the routine SHALL notify the owner with the finding, its evidence and a ready `/opsx:explore` command. It SHALL NOT change code, config or tracker rows.

#### Scenario: Problem found
- **WHEN** a check fails
- **THEN** the notification contains a command that can be pasted into a session

### Requirement: Go-live gate
Live writes SHALL be enabled only after two consecutive clean weekly scans and the owner's confirmation, and at the same time the Claude routines that write the tracker SHALL stop writing.

#### Scenario: Cutover
- **WHEN** live writes are enabled
- **THEN** exactly one writer produces the next run's rows

#### Scenario: Rollback
- **WHEN** live writes are switched off
- **THEN** the runner writes no tracker rows afterwards
