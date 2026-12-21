# signal-calculations Specification

## Purpose
Fixes how weekly volume, extension, mid-week state, late runs and ledger replay are calculated, so results match the strategy skill.

## Requirements

### Requirement: Short sessions excluded from volume
A shortened special session such as Muhurat SHALL count in neither weekly volume nor the session count, while its prices remain in the weekly bar. A full-length special session SHALL count normally.

#### Scenario: Muhurat week
- **WHEN** a week has five regular sessions and one Muhurat session
- **THEN** its volume is the sum of the five and its session count is five

#### Scenario: Full Budget Day session
- **WHEN** a special session runs full length
- **THEN** its volume and session are counted

### Requirement: Extended breakouts are recorded
A breakout too far above its 13-week SMA SHALL be written as WAIT with the measured distance and the limit, and SHALL NOT be dropped.

#### Scenario: Extended trigger
- **WHEN** a triggered close is more than 1.15 times the 13-week SMA
- **THEN** a WAIT signal states both numbers

### Requirement: Overextension threshold from completed stretches
A stretch SHALL start when the weekly close is at least 10 percent above the 13-week SMA and end when it returns to within 2 percent. The threshold SHALL be the median peak of the last three completed stretches, at least two, excluding the current one.

#### Scenario: Current run not counted
- **WHEN** the stock is still inside a stretch that peaked at 18 percent
- **THEN** that peak does not enter the threshold

#### Scenario: Trim fires
- **WHEN** a completed week's distance is at or above the threshold and the position is untrimmed
- **THEN** the verdict is TRIM, unless an exit-sequence signal ranks higher

### Requirement: Mid-week uses current levels
A mid-week check SHALL compute the pivot and required volume from bars up to the last completed week, and SHALL NOT claim volume is behind pace when no requirement is known.

#### Scenario: New pivot since Friday's row
- **WHEN** a tracked stock's stored trigger is older than its current pivot
- **THEN** the check reports the current pivot and required volume

### Requirement: Late runs use the right week
A scan SHALL target the latest completed trading week and SHALL NOT treat an unfinished week as complete, whatever time it starts.

#### Scenario: Friday scan starting Saturday
- **WHEN** the Friday scan is triggered on Saturday
- **THEN** it scans the week that ended Friday

### Requirement: Ledger replay preserves other strategies
After the runner replays the breakout ledger, positions, events and marks of the Orange strategy SHALL be present.

#### Scenario: Replay with Orange positions
- **WHEN** a live run replays the ledger while Orange positions exist
- **THEN** they are restored before the transaction commits
