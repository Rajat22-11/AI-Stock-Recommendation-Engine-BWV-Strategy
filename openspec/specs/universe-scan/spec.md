# universe-scan Specification

## Purpose
Selects weekly breakout candidates by examining the whole eligible NSE universe instead of a narrow pre-screen.

## Requirements

### Requirement: Whole eligible universe
The full scan SHALL evaluate every NSE equity (series EQ or BE) with market capitalisation above the configured minimum, excluding configured non-equity symbols.

#### Scenario: Breakout outside the old screens
- **WHEN** an eligible stock closes above its pivot on qualifying volume but would have failed the former screens
- **THEN** it is evaluated and receives a verdict

#### Scenario: Price history unavailable for a symbol
- **WHEN** history for one symbol cannot be fetched
- **THEN** the run continues, lists the symbol, and ends as partial

### Requirement: Filters apply after the price test
The fundamental filters (debt to equity below 3 for non-lenders, the lender rule for lenders, promoter pledge below 10 percent) SHALL be applied only to stocks that triggered or are within alert distance.

#### Scenario: Known value fails a filter
- **WHEN** a triggered stock has promoter pledge of 12 percent
- **THEN** it is recorded as WAIT with the failed filter named

### Requirement: Lender rule
A company the fundamentals source classifies as a lender SHALL NOT be judged by the debt-to-equity limit for non-lenders. NBFCs and housing finance companies SHALL pass when borrowings to equity is at or below the configured cap and gross NPA is at or below the configured limit; banks SHALL be gated on gross NPA only. The fundamental grade for lenders SHALL use return on equity in place of return on capital employed. All thresholds SHALL be configuration.

#### Scenario: Lender within limits
- **WHEN** an NBFC has debt to equity 3.23, gross NPA 1.06 percent and ROE 18
- **THEN** it passes the fundamental filter

#### Scenario: Lender gross NPA missing
- **WHEN** a lender's gross NPA cannot be read
- **THEN** the name is kept and a data gap names it

#### Scenario: Lender not classified
- **WHEN** the source gives no lender flag for a finance company
- **THEN** the non-lender gate applies and the signal notes it as unclassified

### Requirement: Incomplete coverage is visible
The run record SHALL state how many symbols were eligible, evaluated and failed.

#### Scenario: Coverage below threshold
- **WHEN** fewer than the configured share of eligible symbols were evaluated
- **THEN** no entry is booked and the run ends as partial

### Requirement: Relative strength within the universe
Relative strength SHALL be the percentile of a stock's weighted 3, 6, 9 and 12 month return (weights 0.4, 0.2, 0.2, 0.2) among every stored EQ-series stock with a full year of bars, so that it orders stocks as the Market Strength rating the Claude routine uses.

#### Scenario: Ranking a candidate
- **WHEN** a candidate is evaluated
- **THEN** its signal carries a percentile from 0 to 100
