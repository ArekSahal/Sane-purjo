-- Tables for the strategy app (web/). Every row belongs to one user and row
-- level security keeps users to their own rows. The scheduled jobs
-- (engine/jobs.py) use the service role key, which bypasses RLS.
-- The older backtester tables (d_models, f_portfolio_*) are untouched.

create extension if not exists pgcrypto;

-- Strategies --------------------------------------------------------------
create table if not exists public.strategies (
  id              uuid primary key default gen_random_uuid(),
  user_id         uuid not null default auth.uid() references auth.users (id) on delete cascade,
  name            text not null check (char_length(name) between 1 and 120),
  prompt          text,                         -- the plain-text description the user wrote
  market          text not null check (market in ('us', 'se', 'crypto')),
  spec            jsonb not null,               -- rules, see engine/spec.py
  summary         text,                         -- one-line description from Claude
  explanation     text,                         -- how the rules work, in plain language
  assumptions     jsonb not null default '[]',  -- choices Claude made that the user didn't specify
  status          text not null default 'pending' check (status in ('pending', 'ready', 'error')),
  error           text,
  backtest        jsonb,                        -- metrics, equity curves, warnings (written by the jobs)
  recommendation  jsonb,                        -- latest daily recommendation (written by the jobs)
  is_favorite     boolean not null default false,
  last_run_at     timestamptz,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);
create index if not exists strategies_user_idx on public.strategies (user_id, created_at desc);
create index if not exists strategies_status_idx on public.strategies (status);

-- One row per strategy per trading day, so the history of advice is kept.
create table if not exists public.recommendations (
  id                bigint generated always as identity primary key,
  strategy_id       uuid not null references public.strategies (id) on delete cascade,
  user_id           uuid not null references auth.users (id) on delete cascade,
  as_of             date not null,               -- the close the advice is based on
  action            text not null,               -- trade | rebalance | hold | cash
  is_rebalance_day  boolean not null default false,
  summary           text,
  targets           jsonb not null default '[]', -- [{ticker, weight, price}]
  cash_weight       numeric,
  changes           jsonb not null default '[]', -- [{ticker, action, from, to}]
  next_rebalance    date,
  created_at        timestamptz not null default now(),
  unique (strategy_id, as_of)
);
create index if not exists recommendations_user_idx on public.recommendations (user_id, as_of desc);

-- Paper portfolios ----------------------------------------------------------
create table if not exists public.paper_portfolios (
  id                uuid primary key default gen_random_uuid(),
  user_id           uuid not null default auth.uid() references auth.users (id) on delete cascade,
  strategy_id       uuid references public.strategies (id) on delete set null,
  name              text not null check (char_length(name) between 1 and 120),
  currency          text not null check (currency in ('SEK', 'USD', 'EUR')),
  starting_cash     numeric not null check (starting_cash > 0),
  cash              numeric not null,
  fees_enabled      boolean not null default false,
  fee_pct           numeric not null default 0 check (fee_pct >= 0 and fee_pct <= 5),   -- percent of trade value
  fee_min           numeric not null default 0 check (fee_min >= 0),                    -- minimum fee per trade
  whole_shares      boolean not null default true,  -- stocks trade in whole shares; crypto is always fractional
  holdings          jsonb not null default '[]',    -- [{ticker, quantity, price, value}] in portfolio currency
  value             numeric,
  fx_rate           numeric,                        -- market currency -> portfolio currency at last valuation
  last_signal_date  text,                           -- last strategy decision this portfolio executed
  valued_at         date,
  status            text not null default 'pending' check (status in ('pending', 'active', 'paused')),
  error             text,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now()
);
create index if not exists paper_portfolios_user_idx on public.paper_portfolios (user_id);
create index if not exists paper_portfolios_strategy_idx on public.paper_portfolios (strategy_id);

create table if not exists public.paper_trades (
  id            bigint generated always as identity primary key,
  portfolio_id  uuid not null references public.paper_portfolios (id) on delete cascade,
  user_id       uuid not null references auth.users (id) on delete cascade,
  trade_date    date not null,
  ticker        text not null,
  side          text not null check (side in ('buy', 'sell')),
  quantity      numeric not null,
  price         numeric not null,   -- portfolio currency
  value         numeric not null,   -- portfolio currency
  fee           numeric not null default 0,
  created_at    timestamptz not null default now()
);
create index if not exists paper_trades_portfolio_idx on public.paper_trades (portfolio_id, trade_date desc);
create index if not exists paper_trades_user_idx on public.paper_trades (user_id);

create table if not exists public.paper_snapshots (
  portfolio_id  uuid not null references public.paper_portfolios (id) on delete cascade,
  user_id       uuid not null references auth.users (id) on delete cascade,
  date          date not null,
  value         numeric not null,
  cash          numeric not null,
  primary key (portfolio_id, date)
);
create index if not exists paper_snapshots_user_idx on public.paper_snapshots (user_id);

-- Claude usage, so the Edge Function can cap requests per user per day.
create table if not exists public.ai_requests (
  id          bigint generated always as identity primary key,
  user_id     uuid not null default auth.uid() references auth.users (id) on delete cascade,
  kind        text not null,
  input_tokens  integer,
  output_tokens integer,
  created_at  timestamptz not null default now()
);
create index if not exists ai_requests_user_idx on public.ai_requests (user_id, created_at desc);

-- updated_at ------------------------------------------------------------------
create or replace function public.touch_updated_at() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.updated_at := now();
  return new;
end $$;

drop trigger if exists strategies_touch on public.strategies;
create trigger strategies_touch before update on public.strategies
  for each row execute function public.touch_updated_at();
drop trigger if exists paper_portfolios_touch on public.paper_portfolios;
create trigger paper_portfolios_touch before update on public.paper_portfolios
  for each row execute function public.touch_updated_at();

-- A new paper portfolio starts with all its money in cash.
create or replace function public.paper_portfolio_defaults() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.cash := new.starting_cash;
  new.value := new.starting_cash;
  new.holdings := '[]'::jsonb;
  new.last_signal_date := null;
  new.status := 'pending';
  return new;
end $$;

drop trigger if exists paper_portfolio_defaults on public.paper_portfolios;
create trigger paper_portfolio_defaults before insert on public.paper_portfolios
  for each row execute function public.paper_portfolio_defaults();

-- Row level security ---------------------------------------------------------
alter table public.strategies       enable row level security;
alter table public.recommendations  enable row level security;
alter table public.paper_portfolios enable row level security;
alter table public.paper_trades     enable row level security;
alter table public.paper_snapshots  enable row level security;
alter table public.ai_requests      enable row level security;

-- Strategies: users read and delete their own, and may change name/favorite.
-- New strategies and rule changes come from the generate-strategy Edge
-- Function (running as the user), backtest results from the jobs.
drop policy if exists "own strategies: read" on public.strategies;
create policy "own strategies: read" on public.strategies
  for select to authenticated using ((select auth.uid()) = user_id);
drop policy if exists "own strategies: insert" on public.strategies;
create policy "own strategies: insert" on public.strategies
  for insert to authenticated with check ((select auth.uid()) = user_id and status = 'pending');
drop policy if exists "own strategies: update" on public.strategies;
create policy "own strategies: update" on public.strategies
  for update to authenticated using ((select auth.uid()) = user_id) with check ((select auth.uid()) = user_id);
drop policy if exists "own strategies: delete" on public.strategies;
create policy "own strategies: delete" on public.strategies
  for delete to authenticated using ((select auth.uid()) = user_id);

-- Users may not write backtest results or recommendations themselves.
revoke update on public.strategies from authenticated, anon;
grant update (name, is_favorite, prompt, spec, summary, explanation, assumptions, market, status, error)
  on public.strategies to authenticated;

drop policy if exists "own recommendations: read" on public.recommendations;
create policy "own recommendations: read" on public.recommendations
  for select to authenticated using ((select auth.uid()) = user_id);

drop policy if exists "own portfolios: read" on public.paper_portfolios;
create policy "own portfolios: read" on public.paper_portfolios
  for select to authenticated using ((select auth.uid()) = user_id);
drop policy if exists "own portfolios: insert" on public.paper_portfolios;
create policy "own portfolios: insert" on public.paper_portfolios
  for insert to authenticated with check (
    (select auth.uid()) = user_id
    and (strategy_id is null or exists (
      select 1 from public.strategies s where s.id = strategy_id and s.user_id = (select auth.uid())))
  );
drop policy if exists "own portfolios: update" on public.paper_portfolios;
create policy "own portfolios: update" on public.paper_portfolios
  for update to authenticated using ((select auth.uid()) = user_id) with check ((select auth.uid()) = user_id);
drop policy if exists "own portfolios: delete" on public.paper_portfolios;
create policy "own portfolios: delete" on public.paper_portfolios
  for delete to authenticated using ((select auth.uid()) = user_id);

-- Users can rename, pause/resume and change fees, but not edit cash or holdings.
revoke update on public.paper_portfolios from authenticated, anon;
grant update (name, status, fees_enabled, fee_pct, fee_min, whole_shares) on public.paper_portfolios to authenticated;

drop policy if exists "own trades: read" on public.paper_trades;
create policy "own trades: read" on public.paper_trades
  for select to authenticated using ((select auth.uid()) = user_id);
drop policy if exists "own snapshots: read" on public.paper_snapshots;
create policy "own snapshots: read" on public.paper_snapshots
  for select to authenticated using ((select auth.uid()) = user_id);

drop policy if exists "own ai requests: read" on public.ai_requests;
create policy "own ai requests: read" on public.ai_requests
  for select to authenticated using ((select auth.uid()) = user_id);
drop policy if exists "own ai requests: insert" on public.ai_requests;
create policy "own ai requests: insert" on public.ai_requests
  for insert to authenticated with check ((select auth.uid()) = user_id);
