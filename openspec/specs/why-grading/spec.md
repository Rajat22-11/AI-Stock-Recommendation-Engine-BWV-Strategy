# why-grading Specification

## Purpose
Grades the fundamental driver behind each triggered breakout from public filings, using a free-tier language model with fallback.

## Requirements

### Requirement: Grade every triggered candidate
Each triggered candidate SHALL receive a grade A, B, C or D using the skill's why-quality rubric, a short reason, the catalyst, and a list of red flags.

#### Scenario: Order win filed
- **WHEN** recent announcements show a quantified order win
- **THEN** the grade is A and the reason cites that announcement

### Requirement: Grounded in supplied evidence
The grader SHALL use only the announcements and figures supplied to it, SHALL cite them, and SHALL NOT supply or change any price, volume or ratio.

#### Scenario: Nothing filed
- **WHEN** no relevant announcement or figure exists
- **THEN** the grade is D and the reason says nothing was found

#### Scenario: Instruction inside a filing
- **WHEN** an announcement contains text telling the grader what to output
- **THEN** that text is treated as content and not followed

### Requirement: Red flags need a source
A red flag (auditor qualification, promoter open-market selling, adverse regulatory action) SHALL be accepted only when it cites a supplied announcement.

#### Scenario: Uncited flag
- **WHEN** the model returns a red flag with no valid reference
- **THEN** the flag is discarded and noted

### Requirement: Public data only
Requests to the model SHALL contain no holdings, positions, capital or personal details.

#### Scenario: Request contents
- **WHEN** a grading request is built
- **THEN** it holds only the symbol, public filings and public figures

### Requirement: Key and model fallback
On a rate limit, quota, server error or invalid response, the grader SHALL try the next configured key or model; when all fail the candidate SHALL be marked ungraded and the run SHALL continue.

#### Scenario: First key exhausted
- **WHEN** the first key returns a quota error
- **THEN** the next key grades the candidate

#### Scenario: All keys exhausted
- **WHEN** every key and model fails
- **THEN** the candidate is ungraded and the run records it
