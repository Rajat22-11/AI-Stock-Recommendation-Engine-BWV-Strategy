-- Unadjusted daily bars for every NSE equity, appended from the exchange's daily archive
-- (the `pd` file in PR{ddmmyy}.zip). Prices here are as traded: they are not corrected for
-- bonuses or splits, so `corp_ind` marks days a corporate action applies and the runner takes
-- adjusted history from MCapital for those names. Separate from price_bars, which the
-- ledger reads.
create table if not exists universe_bars (
  symbol text not null,
  bar_date date not null,
  series text not null,
  open numeric,
  high numeric,
  low numeric,
  close numeric not null,
  prev_close numeric,
  volume bigint,
  turnover numeric,
  trades integer,
  hi_52_wk numeric,
  lo_52_wk numeric,
  corp_ind text,
  primary key (symbol, bar_date)
);
create index if not exists universe_bars_by_date on universe_bars (bar_date);
-- Supabase exposes public tables over its API: with no policy, only the owner role can use it.
alter table universe_bars enable row level security;
