# auto-booking Specification

## Purpose
Books qualifying verdicts into the paper ledger without human review, following the existing Claude Friday routine.

## Requirements

### Requirement: Entries book at scan time
A qualifying entry from a completed week SHALL be written as final, with an entry window from the next session to the session before the next full scan, so the ledger can fill it.

#### Scenario: Friday breakout
- **WHEN** a Friday scan finds a graded A breakout
- **THEN** a non-provisional ENTRY is written and no review is awaited

#### Scenario: Unfinished week
- **WHEN** the signal comes from a partial week
- **THEN** it is provisional and the ledger does not fill it

### Requirement: Size follows grade and data quality
Grade A or B SHALL book at full size. Grade C or D, ungraded, or an unverified fundamental filter SHALL book at half size. Existing half-size rules for volatility and liquidity SHALL still apply, without halving twice.

#### Scenario: Grader unavailable
- **WHEN** a triggered candidate is ungraded
- **THEN** it is written as ENTRY_REDUCED

### Requirement: Red flag blocks entry
A candidate with a sourced red flag SHALL be written as NO_GO with the source.

#### Scenario: Auditor qualification
- **WHEN** a cited announcement reports a qualified audit opinion
- **THEN** no entry is booked

### Requirement: Paper only
The system SHALL NOT place, modify or cancel any broker order.

#### Scenario: Entry booked
- **WHEN** an entry is booked
- **THEN** only the paper tracker changes

### Requirement: Shadow mode books nothing
While live writes are off, no tracker table SHALL change.

#### Scenario: Shadow Friday
- **WHEN** a scan runs in shadow mode
- **THEN** would-be entries appear in the audit record and the tracker is unchanged
