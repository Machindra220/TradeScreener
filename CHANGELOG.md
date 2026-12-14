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
