# Setting up the strategy app

The app has four parts:

| Part | Where it runs | What it does |
|---|---|---|
| `web/` | GitHub Pages | The mobile web app: sign in, strategies, today's advice, paper portfolios |
| Supabase | supabase.com (free plan) | Email login and the database (`supabase/migrations/`) |
| `supabase/functions/` | Supabase Edge Functions | Sends your plain-text idea to Claude and saves the rules; starts backtests |
| `engine/` | GitHub Actions (`app-jobs.yml`) | Downloads prices, backtests, writes daily recommendations, moves paper portfolios |

The Claude key and the Supabase service role key only live in GitHub/Supabase
secrets. The web app only gets the public anon key, and row level security keeps
every user to their own data.

## 1. Supabase project

Use a Supabase project you control (a new free one is fine). Note these from
**Project Settings**:

- Project ref: the id in `https://<ref>.supabase.co`
- **API**: the project URL, the `anon` (or publishable) key, and the `service_role` (or secret) key
- **Database**: the database password (reset it there if you don't have it)

Under **Authentication > URL Configuration** set **Site URL** to the app's address,
for example `https://areksahal.github.io/mad-purjo/`, and add the same address to
**Redirect URLs**. Email login works out of the box. Supabase's built-in email
sender is limited to a few emails per hour, which is fine for one person.

After you have created your own account in the app you can turn off
**Authentication > Sign In / Providers > Allow new users to sign up** so nobody
else can join. `ALLOWED_EMAILS` (below) also stops other accounts from using Claude.

## 2. GitHub settings

**Settings > Secrets and variables > Actions**

Secrets:

| Name | Value |
|---|---|
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase service_role / secret key (used by the scheduled jobs) |
| `SUPABASE_ACCESS_TOKEN` | A personal token from https://supabase.com/dashboard/account/tokens |
| `SUPABASE_DB_PASSWORD` | The database password |
| `ANTHROPIC_API_KEY` | From https://console.anthropic.com/settings/keys |
| `GITHUB_DISPATCH_TOKEN` | Optional. A fine-grained token for this repository with **Actions: Read and write**. With it, new strategies are backtested within a few minutes; without it, they wait for the next run (at most 6 hours). |

Variables:

| Name | Value |
|---|---|
| `SUPABASE_URL` | `https://<ref>.supabase.co` |
| `SUPABASE_ANON_KEY` | The anon / publishable key (public) |
| `SUPABASE_PROJECT_REF` | `<ref>` |
| `ALLOWED_EMAILS` | Optional. Your email, so only you can use Claude |

## 3. Deploy

1. **Actions > Deploy Supabase > Run workflow.** Creates the tables, sets the Edge
   Function secrets and deploys the functions. Run it again whenever `supabase/` changes.
2. **Settings > Pages > Build and deployment > Source: GitHub Actions.** Then run
   **Actions > Deploy web app** (it also runs on every push to `main` that touches `web/`).
   GitHub Pages needs a public repository or a paid GitHub plan (Pro is $4/month).
3. **Actions > App jobs > Run workflow** with mode `daily` once to check everything works.

Open the Pages address on your phone, sign up, and add it to your home screen.

## Schedules and costs

- `App jobs` runs every day at 05:30 UTC (06:30 Stockholm in winter) for
  recommendations and paper trading, and every 6 hours to catch new strategies.
  Each run takes a couple of minutes of GitHub Actions time (2,000 free minutes a month on private repos).
- Claude (`claude-opus-5-5` at medium effort) costs a few cents per strategy you
  create or change. Each user is capped at 30 requests a day
  (`MAX_AI_REQUESTS_PER_DAY` Edge Function secret).
- Prices: Yahoo Finance (stocks and crypto) and the ECB via frankfurter.app
  (exchange rates). All free, no keys. Set `APP_US_DATA_SOURCE=fmp` plus `FMP_API_KEY`
  in the workflow to use Financial Modeling Prep for US stocks instead.

## Running things locally

```bash
pip install -r engine/requirements.txt pytest
python -m pytest tests/test_engine.py
SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=... python -m engine.jobs process

cp web/config.example.js web/config.js   # fill in URL + anon key
python -m http.server -d web 8000        # open http://localhost:8000
```

## How strategies work

Claude never writes code. It fills in a fixed rule format (see `engine/spec.py`):
a list of assets, how often to check, entry/exit rules built from indicators
(price, moving averages, RSI, returns, volatility, highs/lows, drawdown), an optional
market filter on the benchmark, optional ranking (e.g. top 3 by 6-month return) and a
weighting. The engine validates the rules before running them.

Decisions use a day's close and trades fill at the next day's close, in backtests and
in paper portfolios alike. Backtests charge `cost_pct` (default 0.1%) per trade.
Paper portfolios use the fees you choose, whole shares for stocks, and convert prices
to the portfolio's currency at the latest exchange rate.
