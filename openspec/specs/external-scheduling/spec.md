# external-scheduling Specification

## Purpose
Starts runs on time in Indian Standard Time from cron-job.org, calling a Render-hosted service that replaces GitHub Actions and GitHub's delayed scheduler.

## Requirements

### Requirement: External triggers only
Runs SHALL be started by an authenticated HTTPS request from cron-job.org, from the owner, or, for dry runs only, from the Claude audit routine, and the service SHALL have no scheduler of its own.

#### Scenario: Observation phase
- **WHEN** live writes are not yet enabled
- **THEN** the audit routine triggers the dry runs and no cron-job.org job exists

#### Scenario: Routine asks for a live run
- **WHEN** the audit routine's request asks for a live run
- **THEN** it is rejected and no run starts

#### Scenario: Weekday trigger
- **WHEN** it is 19:30 IST on a weekday
- **THEN** cron-job.org requests a run in auto mode

#### Scenario: Saturday sweep
- **WHEN** it is 15:00 IST on Saturday
- **THEN** cron-job.org requests the late-bar sweep

### Requirement: Authenticated trigger endpoint
The service SHALL accept a run request only with a valid secret header, SHALL answer 202 without waiting for the scan, and SHALL run the scan in the background.

#### Scenario: Missing or wrong secret
- **WHEN** a request arrives without the correct secret header
- **THEN** it is rejected and no run starts

#### Scenario: Slow scan
- **WHEN** a valid request starts a scan that takes many minutes
- **THEN** the caller receives 202 immediately and the outcome is written to the audit record

### Requirement: Run reference in the response
The 202 response SHALL include a `run_ref` that the run's audit record carries, so the caller can find that record.

#### Scenario: Caller looks up its run
- **WHEN** a caller reads the audit record with the `run_ref` from its 202 response
- **THEN** it gets that run's record, not another run's

#### Scenario: Service asleep
- **WHEN** the first request arrives after the free instance slept
- **THEN** the run still starts after the cold start, within the caller's configured timeout and retries

### Requirement: Repeated triggers are harmless
A second trigger for the same scan SHALL NOT create duplicate signals or bookings.

#### Scenario: Audit re-trigger after success
- **WHEN** a completed scan is triggered again
- **THEN** existing rows are unchanged

#### Scenario: Trigger during a running scan
- **WHEN** a request arrives while a scan is still running
- **THEN** no second scan starts and the response says one is in progress

### Requirement: Explicit live flag
A triggered run SHALL write live only when the request asks for it and live writes are enabled in config.

#### Scenario: Default request
- **WHEN** a trigger does not set the dry-run input
- **THEN** the run is a dry run
