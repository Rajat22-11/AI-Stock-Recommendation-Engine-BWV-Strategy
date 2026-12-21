"""Declared conversions and enumerations: the only numbers allowed outside the config package."""

RUPEES_PER_CRORE = 1e7
DAYS_PER_WEEK = 7
WEEKEND_DAYS = 2
WEEKDAY_FRIDAY = 4  # datetime.weekday(): Monday is 0
SECONDS_PER_MINUTE = 60
SECONDS_PER_HOUR = 3600
MILLIS_PER_MINUTE = 60_000
EPSILON = 1e-9
LAST_MONTH = 12
LAST_DAY_OF_LAST_MONTH = 31
STAGE_TRIM = 2  # signals.stage values
STAGE_ADD = 3
STAGE_EXIT = 4
DEFAULT_PORT = 10000  # Render sets PORT; this is only the local fallback
PERCENT = 100
