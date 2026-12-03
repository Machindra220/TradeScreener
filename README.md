# TradingScreenerApp

A modular stock screening and trading analytics platform built with Flask. Covers NSE India and US markets with screeners, chart pages, scan automation, and a full trading analytics suite powered by Dhan Equity Tax Report imports.

---

## Features

### Core
- Add / Edit / Delete trades with P&L tracking
- Watchlist (India & US), Open Trades, Trade History pages
- Export completed trades to CSV / XLSX / PDF
- Risk Calculator, Research Notes, Trade Playbook
- Statistics dashboard for trading performance

### Screeners — NSE India
- Stage 2 / VOLAR India — Weinstein Stage Analysis with VOLAR metric and RS percentile
- Adaptive RS, RS 4D Streak, Universal Screener (multi-condition)
- HH-HL, IPO Swing, Delivery Surge, EPS Surge, Staircase Breakout
- Trendline Breakout, 52-Week High, Volume Burst, Gap Up
- Momentum Scanner, Quant Screeners, IBD SmartSelect

### Screeners — US Markets
- Stage 2 / VOLAR US — RS vs S&P 500, Stage 2 leader filtering
- HH-HL US, IBD SmartSelect US, Gap / Volume screeners
- Momentum Scanner US, Quant Screeners US

### Chart Pages
- `chart_combined` — multi-indicator combined chart
- `chart_carousel` — carousel view across symbols
- `chart_weinstein` — Weinstein stage chart
- `chart_multiframe` — multi-timeframe view
- All charts use Lightweight Charts v4.2.3 (pinned — v5 has breaking API changes)

### Scan Automation
- Scan Suite — sequential automation runner for all screeners
- APScheduler integration + `scan_runner.py` for Windows Task Scheduler
- Job order controlled by `uploads/scan_suite/suite_config.json`
- Last 30 days history of screener data

### Trading Analytics
- Import Dhan Equity Tax Report (CSV / XLS / XLSX)
- Deterministic dedup — re-importing the same report is safe
- KPI Dashboard — Gross P&L, Win Rate, Avg Winner/Loser, Avg Hold
- Cumulative P&L chart, Monthly P&L bar chart, Holding Period Distribution
- Monthly and Yearly analytics with MoM / YoY comparison
- 10 deterministic behavioral insights (no AI)
- Exports — CSV, XLSX, JSON analytics, PDF report

---

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Flask (blueprints), Python 3.11+ |
| Databases | SQLite — no external DB server required |
| Data | pandas, numpy, yfinance |
| Scheduling | APScheduler, Windows Task Scheduler (`scan_runner.py`) |
| Frontend | Tailwind CSS (Play CDN, dark mode), Alpine.js, Lightweight Charts v4.2.3 |
| Templating | Jinja2 |
| Exports | pandas, openpyxl, xlsxwriter, reportlab |

---

## Installation

### Prerequisites
- Python 3.11 or higher
- Git

### 1. Clone the repository

```powershell
git clone https://github.com/Machindra220/TradingScreenerApp.git
cd TradingScreenerApp
```

### 2. Create and activate a virtual environment

```powershell
python -m venv .venv
.venv\Scripts\activate
```

### 3. Install dependencies

```powershell
pip install -r requirements.txt
```

### 4. Configure environment

Copy the example env file and fill in your values:

```powershell
copy .env.example .env
```

Minimum required values in `.env`:

```
SECRET_KEY=your-secret-key-here
```

All other settings have safe defaults in `config.py`. No external database server is needed — the app uses SQLite automatically.

### 5. Initialise the database

```powershell
python init_db.py
```

This creates all SQLite tables and applies any pending column migrations. The databases are stored in `data/user_data/` and `data/trading_analytics/` — both directories are created automatically.

### Cache Databases

| File | Location | Purpose |
|---|---|---|
| `trading_screener.db` | `data/user_data/` | Trades, watchlists, users, notes |
| `trading_analytics.db` | `data/trading_analytics/` | Analytics, P&L, portfolio data |
| `ind_market_cache.db` | `data/market_cache/` | NSE price history cache (rebuilt on scan) |
| `us_market_cache.db` | `data/market_cache/` | US price history cache (rebuilt on scan) |

**Backup** — copy the two user data DBs before upgrades or migrations:

```powershell
copy data\user_data\trading_screener.db data\user_data\trading_screener.db.bak
copy data\trading_analytics\trading_analytics.db data\trading_analytics\trading_analytics.db.bak
```

Market cache DBs are auto-rebuilt from yfinance on the next scan run — no need to back them up.

### 6. Run the application

**Windows — double-click launcher (recommended):**

```
run_TradeScreener.bat
```

This activates the virtual environment and starts the app via Waitress automatically.

**Or from terminal:**

```powershell
python wsgi.py
```

The app starts at `http://localhost:5006`. Open that URL in your browser.

**Desktop app mode (pywebview window):**

```powershell
python launcher.py
```

Opens the app as a native desktop window without a browser.

---

## Build Windows Desktop App (.exe)

Requires PyInstaller (already in `requirements.txt`):

```powershell
pyinstaller trading_screener.spec
```

The bundled `.exe` is output to `dist/TradingScreener/`. Run `TradingScreener.exe` to launch the app as a standalone desktop application — no Python or browser required.

> **Note:** `dist/` and `build/` are gitignored. Rebuild the `.exe` locally after each update.

---

## Project Structure

```
TradingScreenerApp/
├── app/
│   ├── routes/          # All Flask blueprints (one file per feature)
│   ├── services/        # Business logic — FIFO engine, analytics, insights
│   ├── models.py        # Main app SQLAlchemy models
│   ├── models_analytics.py  # Analytics DB models (separate SQLite bind)
│   └── templates/       # Jinja2 HTML templates
├── data/
│   ├── sectors/         # NSE sector constituent CSVs (committed — required)
│   ├── user_data/       # trading_screener.db (auto-created, gitignored)
│   ├── trading_analytics/   # trading_analytics.db (auto-created, gitignored)
│   ├── market_cache/    # yfinance price cache (auto-created, gitignored)
│   ├── nifty_500.csv    # Static index constituent lists
│   ├── snp500.csv
│   └── sector_list.csv
├── uploads/             # Screener result JSON files (auto-created, gitignored)
├── tests/               # pytest test suite + DB migration utility
├── config.py            # App configuration (reads from .env)
├── init_db.py           # One-time DB setup and column migration
├── run.py               # Development server entry point
├── scan_runner.py       # Windows Task Scheduler integration
├── requirements.txt
└── .env                 # Not committed — create from .env.example
```

---

## Scan Automation (optional)

To run screeners on a schedule using Windows Task Scheduler:

```powershell
python scan_runner.py --market IND    # NSE India screeners
python scan_runner.py --market US     # US screeners
```

---

## Trading Analytics Quick Start

1. Log in to [dhan.co](https://dhan.co) → Reports → Tax Report → Equity
2. Download your financial year report as **XLSX**
3. Go to `http://localhost:5005/trading-analytics/upload`
4. Drop the file → **Validate** → **Import**
5. View the dashboard at `http://localhost:5005/trading-analytics`

---

## Tests

```powershell
python -m pytest tests/ -v
```

The `tests/migrate_analytics_db.py` script handles incremental DB schema migrations when upgrading between versions:

```powershell
python tests/migrate_analytics_db.py
```

---

## Known Limitations

| Limitation | Detail |
|---|---|
| Dhan Tax Report only | Analytics sourced from manual report import, not live API |
| Gross P&L only | Brokerage, STT, GST not included in analytics |
| Calendar days | Holding period in calendar days, not trading days |
| NSE/BSE equity only | F&O and other segments not supported |
| Single account | One Dhan account per deployment |

---

## Author

Built and maintained by **Machindra** — solo development.
