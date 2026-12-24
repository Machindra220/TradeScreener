# Changelog

## v1.0 — 28-09-2025
- Initial public release
- Trade dashboard with P&L tracking
- Excel export with filters
- Resource pinning and last accessed tracking
- Seperate Completed Trades page
- Secure config via environment variables
- Watchlist page
- Trades history Page
- Notes page 
- Simple statistics for our trading performance tracking

## [v1.1.0] - 2025-09-30
### Added
- View button in `trade_history.html` with consistent styling
- Unified button layout for Apply / Export / Print
- Reuse of dashboard delete route for completed trades

### Changed
- `trade_history()` now includes `trade.id` for action buttons
- Redirect after delete now respects `request.referrer`

### Fixed
- Button size inconsistencies between view and delete
- Internal server error from missing `id` in enriched dictionary

## [v1.2.0] - 2025-09-30
### Added
- DB Schema is placed in ./app/db/schema.sql
- Risk calculator page according our investment value
- Button size inconsistencies updated to all pages
- Modified dashboard page table view columns

## [v1.3.0] - 2025-10-04
### Added
- Register and Login Page modified with alternate options
- Users table id query updated in schema
- Modified navigation bar collapsible for mobile for screens less than 768px
- Added Stats charts for Profit/Loss by Date, week and Monthly bars
- Corrected Remaining quantity after partial exits, Realized PnL after Partial Exit, corrected invested amount for remaining quantity. 
- On Dashboard Page added remaining quantity column in the table, added visual indicator for partial exits

## [v1.3.0] - 2025-10-04
### Added
- Menu view modified, Toggle menu bug fix
- Pinned Tools Made Compact
- Dashboard page status merged to stock name

## [v1.4.0] - 2025-10-16
### UI Refinements
- Navigation & Layout Refinement
- Tailwind UI Enhancements
- Navigation bar redesigned for clarity and responsiveness
- Logo anchored to left for consistent branding
- Menu items spaced with gap-3 and whitespace-nowrap to prevent wrapping
- Improved hover and active states using Tailwind variants
- Mobile menu toggle retained with clean visibility control
- Pinned resources section styled with consistent spacing and hover feedback
- Added Footer layout
- Responsive flex layout with sm:flex-row
- Hover states improved for links
- Global layout uses flex flex-col min-h-screen to ensure sticky footer behavior

## [v1.5.0] - 2025-10-18
### Added
- List Top 20 Performers from NSE 200, NSE 500 and BSE 200
- Added Incomplete Trades with no buy/sell entries
- Added Screeners -Stage 2 stocks, Delivery Surge > 4x, Sector Analysis
- Stage 2 stocks saved to database from last 30 days
- Sectorwise stage 2 stocks screener
- Collapsible vertical sidebar navigation menu

## [v1.6.0] - 2025-10-28
### Added
🚀 New Features
*Stage 2 Delivery Screener
Screens stocks from latest Stage 2 saved entries (deduplicated by symbol)
Filters stocks with delivery spike ≥ 3x
Calculates and displays: Date, Symbol, Price, Volume, Delivery Spike, ROC (21D), RS vs Index, and Tag
Tags: 🔥 Strong (≥6x), ⚡ Moderate (≥4x), 📈 Mild (≥3x)
*Persistence Layer
Created new table stage2_delivery_stock to store daily screener results
Saves one record per stock per day, updates if values change
Automatically retains only last 30 days of data
*Stage 2 Delivery History Page
Lists all saved records from the past 30 days
Includes persistence tags: 🔥 30D, 📆 15D, 🕒 7D, ⏳ 3D
Supports symbol filtering

🔍 Enhancements
Sorting & Filtering
Added multi-field sorting to screener: Volume, Delivery Spike, ROC (21D), RS vs Index
Added symbol filter and reset sorting option
UI Improvements
Added tooltips to all sidebar links (matching page names)
Added copy-to-clipboard button for stock symbols in all tables

## [v2.0.0] - 2026-12-03
### Added
- Full Trading Analytics suite — import Dhan Equity Tax Report (CSV/XLS/XLSX)
- FIFO trade matching engine with deterministic dedup (safe to re-import)
- KPI Dashboard — Gross P&L, Win Rate, Avg Winner/Loser, Avg Hold Days
- Cumulative P&L chart, Monthly P&L bar chart, Holding Period Distribution
- Monthly and Yearly analytics pages with MoM / YoY comparison
- 10 deterministic behavioral insights engine
- Exports — CSV, XLSX, JSON analytics, PDF report
- Rolling 252-day RS percentile time series on India and US chart pages
- Go-to-top button on all authenticated pages
- Monthly and Yearly insights pages
- Symbol-click chart navigation from screener tables

### Changed
- Chart pages upgraded with multi-indicator layout
- Notes page UI updated

### Fixed
- Deprecated `utcnow()` replaced with timezone-aware datetime throughout
- Trendline screener accuracy fix

### Maintenance
- Removed legacy `initdb/` folder (obsolete PostgreSQL schema)
- Removed unused packages from `requirements.txt` (Google AI, HuggingFace, peewee, pillow, mangum, pystray, narwhals, networkx, sympy, mpmath — 22 packages removed)
- Repo migrated and published to GitHub as `TradeScreener`

## [v2.1.0] - 2026-12-13
### Added
- Trendline Breakouts (India and US): relative-strength confirmation — CRS % (Mansfield-style, above 0 = outperforming the index), RS Breakout (CRS line new 60-day high or break of its own falling trendline), "RS Confirmed" when price and RS break out together, and Very High / Confirmed / High + RS confidence levels
- Trendline Breakouts: Down-Day alpha and Defensive columns (alpha of at least +0.2 and a rising RS line), a Defensive filter chip, and a weak-index banner when the index is below its 50-day average
- Trendline Breakouts: 0-100 Score column and a "Top 20" shortlist chip (opens by default after a fresh scan); every table column is now sortable
- Trendline Breakouts Guide (`/trendline-guide`) with page links and a nav entry in Guides
- Rocket Stocks split into separate pages: US (`/rocket-stocks`) and India (`/rocket-stocks-india`); old `?market=IND` links redirect
- Shared "Showing X of Y" live row counter for results tables that had none (chips, search, sorting and late-loading tables)
- Minervini · VCP · TechFund Guide covering the three screeners, with Guide buttons on each screener page; TechFund section expanded (controls, columns, chips, usage, data limits)
- Shared icon-button styles (edit, delete, view, close, refresh) in the base layout, with titles and "This cannot be undone" delete confirmations

### Changed
- Icon buttons applied across Dashboard, View Trade, Edit Trade, Watchlist, India/US Watchlists, Resources, Trade Journal, Position Tracker, Cache Admin, Notes (cards and view popup), Trade Playbook, Account and the screener clear/remove buttons; Edit Note and Edit Watchlist headings use proper icons
- Table headers darkened to match the Volar screener on View Trade and Resources
- Trade Playbook now follows the light/dark theme
- Qullamaggie guide and the Candle Pattern, Stage Analysis, Trading Fundamentals and Adaptive Screener guides now follow the light/dark theme
- Weekly Reversal made strict: prior 20%+ decline, higher swing low, close above the swing high between the two lows, rising 10-week EMA, volume at least 1.2x and a strong close (India 77 → 8 on test data)
- Trendline Signal Reference text corrected (High Confidence uses 1.2x volume and RSI 55-72; 52W High group is within 10% of the prior high)

### Fixed
- Rocket Stocks India scan: separate progress per market, errors shown on the page instead of leaving the button stuck, and no more landing on the US tab after an India scan
- Navigation label showing "&amp;" for the Adaptive Volar & RS 4D Guide

## [v2.2.0] - 2026-12-14
### Added
- Candlestick Screener confidence score (0-100) per setup: pattern quality, signal-bar volume, location (20-bar low/high or trend) and higher-timeframe agreement; new Score and Vol columns
- Candlestick Screener now scans Daily, Weekly and Monthly in one run (weekly/monthly built from daily data, completed bars only); Weekly and Monthly tables below the daily table list confident setups only
- Filter chips: Confident / All found / Bullish / Bearish on the daily table; All / Bullish / Bearish / Most confident (65+) / Higher-TF agrees on the Weekly and Monthly tables
- Bearish setups get sell-below entry and mirrored SL/targets; CSV export covers all three tables with score, direction and reasons
- Pattern Guide: "How the Screener Qualifies a Setup" section and a "Screener" rule row on every candlestick card

### Changed
- Pattern detection now needs the right prior trend (8 bars, 1.5x ATR) for reversals and ATR-scaled candle sizes; Engulfing, Piercing, Dark Cloud, Morning/Evening Star, Soldiers/Crows, Hammer-type patterns check proper candle geometry
- Doji, Spinning Top and Inside Bar are neutral and no longer counted as bullish; Bull Flag and Pocket Pivot require an uptrend and are daily only
- Timeframe selector removed (all three timeframes are always scanned); the page opens on the Confident list
- Pattern Icon Reference and sector filters now apply to the Daily, Weekly and Monthly tables

### Fixed
- Candlestick Screener listed ~183 bullish stocks because patterns fired with no trend context and neutral-only stocks counted as bullish
- Pattern icons for "Marubozu Bullish/Bearish", "Piercing Line", "Dark Cloud Cover" and "Spinning Top" now display
- Rescan required: saved results from before this version lack the new fields

## [v2.3.0] - 2026-12-17
### Added
- Scan Suite price warm-up: before the first job, every stale symbol already in the India and US price caches is refreshed once in bounded-parallel batches (60 symbols per batch, 6 workers), so jobs read fresh local data instead of each triggering one-by-one yfinance fetches (India: 2,379 symbols in about 2.5 minutes on test). Runs for the scheduled run, the HTTP runner and the page's "Run all" button; the page shows "Refreshing India/US prices…"
- `/scan-suite/prefetch-prices` and `/scan-suite/prefetch-status` endpoints for the page runner
- Dashboard live price fallback: open trades whose symbol is missing from the price cache (e.g. a fresh IPO like ANT) now get their last close from yfinance, so unrealized P&L shows. Requests are paced (one symbol at a time, at least 1.2s apart), capped at 5 live lookups per page load, remembered for 5 minutes (failures for 10), read-only (nothing is written to the cache databases) and failure-safe (a failed lookup leaves the row unpriced as before)
- IPO Lists Guide (`/ipo-lists-guide`, in the Guides menu): where to find US and India recent-IPO lists, a tested script that builds an India recent-listings CSV from NSE's listing files, a filter script for the Nasdaq stock screener download, the CSV format the screeners accept, the minimum price history each screener needs, and caveats (NSE listing dates are not always IPO dates)

### Changed
- Scan Suite completion polling is now every 1 second (was 5s server-side and 2s in the page) with a shorter start-up wait; a job is accepted as finished as soon as it stops running, with a minimum wait only when it was never seen running (about 4-6 minutes saved over a 47-job run)

### Notes
- Safe fallback: warm-up only touches symbols that already have cached bars (gap under 15 days); anything it cannot refresh, or any warm-up error, leaves the data unchanged and the normal per-symbol fetch handles it as before

## [v2.4.0] - 2026-12-19
### Added
- Scan Suite page: a "Refreshing prices" row above the job list showing live India/US warm-up progress, then a summary (symbols refreshed per market)
- Scan Suite parallel lanes: US and India jobs now run side by side (both the page's "Run All Scans" and the scheduled run), guarded by lock rules so nothing that could clash overlaps:
  - jobs that call yfinance themselves (Stage 2, Trendline, IBD, TechFund, HH/HL, VOLAR Stage 2, Candle, Qullamaggie, Rocket, Adaptive VOLAR) run one at a time across both lanes, so Yahoo sees the same traffic as before
  - the US and India versions of screeners that share one progress/state object (VCP, Universal, MA, Adaptive 4D, Staircase, Pattern) never run together
  - the remaining jobs, which read the warmed local price cache, run in parallel
- Jobs waiting for another lane show "Waiting for its turn…"; set `"parallel_lanes": false` in the suite config to go back to one job at a time
- The price warm-up itself still runs India then US (it is the yfinance-heavy step)
- **Next Doubler Candidates** table under the Rocket Stocks table (India and US pages): a ranked watch-list built from a study of 2010-2025 Indian stock history. A stock is listed when its 12-month strength is in the top 40% of the scanned list, its 50-day average volume is at least 1.2x the 200-day, its ATR is at least 3% of price and it is in a Stage 2 uptrend. Stocks that already doubled are left out.
- Rocket Stocks guide: new section 10 explains the table, its rule, the study behind it, the columns and the limits.
- Export CSV button on the Next Doubler Candidates table (`/rocket-stocks/export-candidates`), including the growth columns and label. The existing export is unchanged.
- Growth columns (EPS growth, revenue growth, ROE, debt/equity) and a growth label (Tripler growth, Strong, Weak, Data missing) for the top 40 candidates. They are information only and never remove a stock from the list.
- Each scan appends its candidates and growth data to `uploads/rocket_screener/doubler_candidates_history_<market>.jsonl`, so which fundamentals really improve the odds can be tested after several months of data.

### Changed
- Price warm-up now covers only the suite's standard universes (Nifty 750 / Nifty 500 for India, S&P 500 for US; about 824 + 493 symbols) instead of every symbol ever cached (about 3,170 + 560). Symbols outside these lists are fetched by the normal per-symbol path when a scan needs them. Setting `"prefetch_scope": "all_cached"` in the suite config restores the old behaviour
- Price data now comes from the shared price cache first, with yfinance used only for symbols or indices the cache does not have (new `cached_history()` helper):
  - Rocket Stocks market-trend check (^NSEI / ^IXIC)
  - Qullamaggie benchmark (^CRSLDX / ^GSPC)
  - Candle Screener RS column (previously downloaded 6 months of prices for every listed stock on each page load)
  - Stage 2 Launchpad page, Top Performers (1-year returns, delivery-surge price history) and Period Performers (1M/3M/6M returns)
- Charts and the fundamentals lookups (EPS, sector, quarterly financials) still use yfinance directly, as they need live or non-price data

### Fixed
- Price warm-up could hang indefinitely if yfinance stalled on a batch (the Scan Suite page showed 0 jobs running for 10+ minutes). Each batch download now has a 2-minute watchdog; a stalled batch is skipped (those symbols are fetched normally later) and two stalls in a row end the warm-up. The page also stops waiting after 3 minutes without progress and starts the scans anyway

### Notes
- Cached bars are not re-adjusted for later dividends, so a few values (for example RS or 1-year return) can differ slightly from a fresh yfinance download
- This is a watch-list, not a forecast: in the study about 20% of such stocks doubled within a year and about 18% lost more than 20%.
- Run a new Rocket scan to fill the table; existing saved results show no candidates until then.

## [v2.5.0] - 2026-12-20
### Changed
- **Stage 2 Delivery Screener rebuilt.** It used to read its stock list from the `stage2_stocks` database table, which is empty, so a scan never returned anything; its 30-day price window also held fewer bars than the 22 it required. It now works like the Volar screener:
  - CSV / XLSX file selector with drag and drop, a pinned source, "Use Default" and "Clear". The default list is `nifty_500.csv`.
  - A "Stage 2 trend only" switch (price above the 150-day and 50-day averages, 150-day above a rising 200-day).
  - Prices come from the shared price cache, so a scan of 500 stocks takes seconds.
  - Results are saved: the page shows the last scan on reload, and the symbol filter and sort now work (the filter form used to reload an empty page).
  - Scan history (last 5) with Restore, and an Export CSV button that follows the current filter and sort.
  - New columns: distance from the 52-week high; clickable column sorting; coloured Strong / Moderate / Mild tags.
- Scan info line now matches the Volar screener: benchmark, price data as-of date, cache hits vs yfinance fetches, scanned / passed counts and how many were excluded (spike but not Stage 2, or no price data).
- Filters apply instantly without a page reload: symbol box, sort dropdown and chips (Strong / Moderate / Mild spike, Beating Nifty, Near 52W High); the Export CSV link follows them.
- Source files are read BOM-safe (UTF-8 BOM and its mis-decoded form are stripped from headers and symbols), and the export is written as UTF-8 with BOM so Excel opens it cleanly.
- Removed a stray byte-order mark from the start of the Stage 2 Delivery screener and history templates.
- Stage 2-filtered scans still add their hits to Stage 2 Delivery History.

### Fixed
- India and US RS charts: the Open / High / Low / Close / Volume / RS %tile readout (and the 52-week figure on the US chart) is now drawn on the price pane, so it stays visible in fullscreen. It follows the pointer and shows the latest candle when the pointer is off the chart. The separate bar above the chart is no longer shown.
- **India Watchlist no longer hides saved stocks.** "Add to India Watchlist" (from Adaptive RS 4D, Volar and other screens) always saved the stock, but the watchlist page re-ran the Volar Stage 2 rules and silently dropped any stock that was below its 200-day EMA, pulled back 30% or more, or had too little history. Every saved stock is now listed; those that fail the rules show a status badge (for example "Below EMA200" or "Pullback ≥ 30%"). Scans still apply the rules strictly. The US Watchlist had the same problem (6 of 12 saved stocks were hidden) and is fixed the same way.

## [v2.6.0] - 2026-12-22
### Added
- **Weekly Uptrend table** under the main table on the India and US Stage2 Screener pages: stocks in a weekly (Weinstein-style Stage 2) uptrend, built from weekly bars. A stock is listed when its weekly close is above a rising 30-week average, within 10% of the 52-week high, its 13-week return beats the index and its weekly volume is expanding (last 4 weeks above the 4 before). Ranked by a 0-100 score; columns include the 30W MA, distance above it, 13-week return and vs-index, RS percentile within the table, up-weeks %, volume trend and whether the stock also passes the daily Stage 2 rules. It has its own Export CSV button, a copy-ticker icon and is saved with each scan.
- Only completed weeks are used: a mid-week run reports the last completed week, a Friday-close or weekend run includes the week just ended.
- The table covers every scanned stock, not only those passing the daily Stage 2 rules.

### Notes
- The scan now loads about 66 weeks of weekly bars (was about 13); the first scan after this update can take a few extra minutes while the weekly price cache fills, later scans reuse it.
- Run a new Stage2 scan to fill the table; existing saved results show no weekly table until then.
- A watch-list, not a forecast.

## [v2.7.0] - 2026-12-24
### Added
- **Sigma Line Swing Screener** (India and US, new pages in the sidebar): long-side swing setups built from Dr. Pravin Mokashi's sigma line rules. Tide, wave and ripple lines are rebuilt as step lines from swing highs and lows (green bullish, red bearish, white mixed). Signals: **Fresh Buy** (all three lines green plus a blue dot, wave/ripple up breakout or bearish fakeout in the last few bars, price within 8% of the wave line), **Trending** (all green with higher highs and higher lows) and **Pullback** (tide and wave green, ripple red). Columns: ripple/wave/tide levels, % above the wave line, safe stop (previous minor low) and risk %, 63-day return and RS percentile, volume trend, warning flags (LH+LL bars, extended, long segment, weak close) and a 0-100 score. Daily or weekly timeframe, file selector with Clear, last 5 scans with restore, Export CSV (UTF-8 BOM), copy-ticker icon.
- **Sigma Line Chart** (`/sigma-chart`): bar chart with the tide, wave and ripple step lines, bull and bear average lines, blue/pink dots and mixed-colour bars as on the TradingView indicator; daily or weekly; swing sizes for the three lines are adjustable so the lines can be matched to the original. A side panel shows the signal, stops and warning flags. Symbols in the screener open this chart.
- **Sigma Line Guide** (`/sigma-line/guide`, sidebar Guides): what the lines, colours, dots, breakouts and fakeouts mean, how to read the screener and chart, trading rules, a simple routine and limits.
- Screener info section like the Volar screeners: last run, source, timeframe, line swing sizes, price data date, cache hits vs yfinance, run time, scanned vs setups and the **skipped stocks with reasons**; per-scan **Export** in the last-5-scans history; add-to-watchlist star and copy-ticker icon on every row.
- Sigma Line Chart is in the Charts section; it also has Copy ticker and Add to watchlist buttons.
- **TradingView Pine Script v6** (`SigmaLine_Swing.pine`, download or copy from the guide): tide/wave/ripple step lines, bar colours, dots, bull/bear lines, breakout (B), fakeout (F) and flip markers, BUY / EXIT labels with entry, safe-stop and trailing-stop lines (gap-up rule), support/resistance, latest trough/peak, momentum table, 8 alerts, closed-bar signals only. Not yet compiled in TradingView.
- Sigma Line Guide additions: chart markers legend, mistakes / checklist / FAQ, and a table separating the published rules from this app's approximation. Plus a step-by-step trade playbook: entry conditions, stop-loss placement and position sizing, trailing, exits, partial profit and re-entry, with a worked example.
- Sigma Line Guide: References section (official website, YouTube channel, source PDFs and screenshots, in-app links).
- Sigma Line Chart: lines / signals / swing-size checkboxes moved into a "Chart options" dropdown and remembered for every symbol (cleaner defaults: breakouts, fakeouts, support/resistance and trough/peak off); Wide Mode (Alt+W) now also widens pages capped by max-w-screen-* (Sigma Line screener and chart).
- Sigma Line Chart: Soft colour palette by default (muted green / red, grey-blue background, thinner tide and wave lines) to cut glare; "Classic (TradingView neon)" selectable in Chart options and remembered.
- Sigma Line Chart: muted marker and level colours (breakout, fakeout, BUY / EXIT, dots, stops, support/resistance) in the Soft palette; Fullscreen fixed: chart height is restored on exit, a floating exit button was added, and a full-window overlay is used when the browser blocks the Fullscreen API.
- Sigma Line screener (India and US): "Columns" dropdown to hide or show table columns (Compact / Show all presets), remembered in the browser; CSV and Excel exports always keep every column.
- Sigma Line Chart: Fullscreen now keeps the toolbar (symbol, timeframe, Chart options, Watchlist) and the Sigma read panel visible next to the chart.
- Sigma Line engine: breakout, flip-complete and fakeout events (both directions), momentum labels, latest trough/peak with support/resistance, and entry/safe-stop/trailing-stop/exit trades (with the gap-up rule); all exposed by the chart data route. New `tests/test_sigma_line.py` (22 tests) covers the documented rules, no look-ahead/repainting and mirror symmetry.
- Sigma Line Chart: candlestick/OHLC switch, fullscreen, "signals for" line selector, breakout (B), fakeout (F) and flip markers, BUY / EXIT markers with trade return, support/resistance, latest trough/peak and entry / safe-stop / trailing-stop lines, plus momentum, levels and trade rows in the Sigma read panel.
- Sigma Line Screener: 19 selectable conditions with ALL (AND) / ANY (OR) logic (blue dot, above bull line, strong momentum, breakout, potential breakout, fakeout reversal, fresh flip, volume, watchlist candidate, bearish set and more); every analysed stock is kept with company name (when the file has one), trend, day %, bull/bear line, momentum, breakout, dot, volume, signal date and stops; sortable columns; ticked-row selection; watchlist add and remove; Excel export (scan info + skipped sheets) and CSV of ticked or filtered rows with the filter text; file report (valid / invalid / duplicate symbols), cache misses, skipped symbols listed with reasons; history shows bull/bear/skipped/cache/run time and supports compare and delete.

### Notes
- The sigma line formula is not published, so the lines are an approximation built from the published rules and charts; levels can differ slightly from the TradingView indicator.
