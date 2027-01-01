"""Central registry for the Screener Hub page (/screeners).

To list a new screener, add ONE dict to SCREENERS below. Nothing else needs to change.

Fields
  id          unique slug
  name        name shown on the card
  summary     2-3 sentence plain-language description
  finds       short list of "stocks you can find" lines, written from the screener's real rules
  categories  filter categories (see CATEGORY_ORDER)
  tags        small keyword chips (also searchable)
  routes      {"IND": endpoint, "US": endpoint} or {"ALL": endpoint}; Flask endpoint names, not URLs
  status      "available" shows on the hub; anything else is hidden (for unfinished screeners)
  order       default display order (lower first)

Links are built with url_for() from real endpoints. If an endpoint is missing from the running
app, that link is dropped, and a screener with no working link is left off the page, so the hub
can never show a dead link.
"""
from flask import current_app, url_for

CATEGORY_ORDER = [
    "Trend Following", "Momentum", "Breakout", "Volume", "Pattern",
    "Fundamentals", "Swing Trading", "IPO", "Quantitative", "Bearish",
]

MARKET_LABEL = {"IND": "🇮🇳 India", "US": "🇺🇸 US", "ALL": "Open Screener"}

SCREENERS = [
    {
        "id": "volar-stage2", "name": "Volar Stage 2",
        "summary": "Scans your stock list for Stage 2 uptrends and ranks them by relative strength against the market benchmark. Stocks that are below the 200 EMA, have pulled back too far, or have gaps in their data are dropped.",
        "finds": ["Stocks in a Stage 2 uptrend above the 200 EMA", "Relative-strength leaders ranked against the benchmark", "Strong stocks that have not pulled back too deeply"],
        "categories": ["Trend Following", "Momentum"], "tags": ["Stage 2", "Relative strength", "EMA 200"],
        "routes": {"IND": "volar_ind.volar_process", "US": "volar_us.volar_us_process"}, "status": "available",
    },
    {
        "id": "adaptive-rs", "name": "Adaptive RS",
        "summary": "An adaptive relative-strength version of the Volar scan. It keeps stocks that are above the 200 EMA and ranks them by how strongly they are outperforming the benchmark.",
        "finds": ["Stocks above the 200 EMA with strong relative strength", "Stocks whose relative strength is improving against the benchmark"],
        "categories": ["Trend Following", "Momentum"], "tags": ["Relative strength", "Adaptive", "EMA 200"],
        "routes": {"IND": "volar_ind_adaptive_bp.volar_ind_process", "US": "volar_us_adaptive_bp.volar_us_process"}, "status": "available",
    },
    {
        "id": "rs-4d", "name": "RS Streak (Consecutive Gains)",
        "summary": "Finds stocks whose relative strength against the benchmark has been rising day after day. Stocks without a long enough streak, or with data gaps, are left out.",
        "finds": ["Stocks with a run of consecutive relative-strength gains", "Stocks quietly outperforming the index day after day"],
        "categories": ["Momentum"], "tags": ["Relative strength", "Streak"],
        "routes": {"IND": "adaptive_4d.adaptive_4d_india_view", "US": "adaptive_4d.adaptive_4d_us_view"}, "status": "available",
    },
    {
        "id": "rs-roc", "name": "RS + ROC Momentum",
        "summary": "Combines relative strength against the benchmark with rate of change (ROC) to find stocks that are both leading the market and accelerating. Stocks below the 200 EMA are dropped.",
        "finds": ["Stocks leading the benchmark on relative strength", "Stocks with positive and rising rate of change", "Leaders trading above the 200 EMA"],
        "categories": ["Momentum"], "tags": ["RS", "ROC", "Momentum"],
        "routes": {"IND": "rs_roc.rs_roc_momentum_process", "US": "rs_roc_us.rs_roc_us_momentum_process"}, "status": "available",
    },
    {
        "id": "gap-volume", "name": "Gap & Volume (Stage 2 Alpha Leaders)",
        "summary": "Looks for Stage 2 alpha leaders that show gap and volume activity. It is meant for stocks where large buyers may be stepping in.",
        "finds": ["Stage 2 leaders with gap-up activity", "Stocks showing heavy volume alongside strength"],
        "categories": ["Volume", "Momentum"], "tags": ["Gap", "Volume", "Stage 2"],
        "routes": {"IND": "gap_volume_india.gap_volume_india_process", "US": "gap_volume.gap_volume_scan_process"}, "status": "available",
    },
    {
        "id": "stage2", "name": "Minervini Stage 2",
        "summary": "Checks stocks against Mark Minervini's Stage 2 trend conditions, with relative strength measured against the market benchmark. Each result shows its RS trend and how close it is to its 52-week high.",
        "finds": ["Stocks that meet the Stage 2 trend conditions", "Stocks near their 52-week high", "Stocks whose relative strength is accelerating or fading"],
        "categories": ["Trend Following"], "tags": ["Stage 2", "Minervini", "52-week high"],
        "routes": {"IND": "stage2_india.stage2_india_view", "US": "stage2_screener_us.stage2_us_view"}, "status": "available",
    },
    {
        "id": "hh-hl", "name": "HH-HL Trend",
        "summary": "Finds stocks printing a staircase of higher highs and higher lows. You can run it on daily, weekly or monthly bars, and stocks with strong relative strength are starred.",
        "finds": ["Stocks making higher highs and higher lows", "Relative-strength leaders (starred)", "Trends on daily, weekly or monthly charts"],
        "categories": ["Trend Following"], "tags": ["Higher highs", "Higher lows", "Multi-timeframe"],
        "routes": {"IND": "hh_hl_india.hh_hl_view", "US": "hh_hl_us.hh_hl_us_view"}, "status": "available",
    },
    {
        "id": "ibd", "name": "IBD SmartSelect Grader",
        "summary": "Grades stocks IBD-style with one composite score: relative strength (50%), earnings growth (35%) and accumulation/distribution (15%). Only stocks above the 200 EMA are graded.",
        "finds": ["Stocks with a high composite rating", "Strong relative strength with earnings growth behind it", "Stocks with net buying volume over 20 days"],
        "categories": ["Fundamentals", "Momentum"], "tags": ["IBD", "RS rating", "EPS rating"],
        "routes": {"IND": "ibd_engine_ind.ibd_india_scan_process", "US": "ibd_engine_us.ibd_us_scan_process"}, "status": "available",
    },
    {
        "id": "delivery-surge", "name": "Delivery Surge",
        "summary": "Finds NSE stocks where delivery volume is far above the 20-day average and relative strength against the Nifty 500 is positive. High delivery suggests real buying rather than intraday trading.",
        "finds": ["Stocks with unusually high delivery volume", "Volume spikes against the 20-day average", "Positive relative strength vs the Nifty 500"],
        "categories": ["Volume"], "tags": ["Delivery", "NSE", "Volume spike"],
        "routes": {"IND": "delivery_surge.delivery_surge_process"}, "status": "available",
    },
    {
        "id": "us-vol-surge", "name": "US Institutional Volume Surge",
        "summary": "Finds S&P 500 stocks with volume far above the 20-day average and a strong close, with positive relative strength. A dollar-volume floor keeps out thinly traded names.",
        "finds": ["Volume at 2x the 20-day average or more", "Closes in the upper part of the day's range", "Sufficient dollar volume and positive RS vs the S&P 500"],
        "categories": ["Volume"], "tags": ["Institutional", "Volume surge", "S&P 500"],
        "routes": {"US": "us_vol_surge.us_vol_surge_process"}, "status": "available",
    },
    {
        "id": "stage2-delivery", "name": "Stage 2 Delivery",
        "summary": "Takes Stage 2 stocks and shows the ones that also had a delivery-volume spike. Stocks with a spike that are not in Stage 2 are counted separately and left out.",
        "finds": ["Stage 2 stocks with a recent delivery spike", "Uptrends backed by genuine buying"],
        "categories": ["Volume", "Trend Following"], "tags": ["Delivery", "Stage 2"],
        "routes": {"IND": "stage2_delivery.stage2_delivery_screener_view"}, "status": "available",
    },
    {
        "id": "ll-lh", "name": "Stage 3 LL-LH Breakdown",
        "summary": "Finds stocks forming lower lows and lower highs, the pattern of a weakening trend. It shows the swing low, the risk to the swing high and the dominant bearish sectors.",
        "finds": ["Stocks making lower lows and lower highs", "Weak stocks with a defined stop (swing high)", "Sectors with the most bearish stocks"],
        "categories": ["Bearish"], "tags": ["Breakdown", "Downtrend", "Short candidates"],
        "routes": {"IND": "ll_lh_india.ll_lh_view"}, "status": "available",
    },
    {
        "id": "quant", "name": "Quantitative & StatArb",
        "summary": "Statistical swing screeners, including stocks that look undervalued on a PCA-residual basis (s-score below -1) and a Hidden Markov Model that spots moves from accumulation into momentum expansion.",
        "finds": ["Stocks undervalued versus their statistical peers", "Stocks moving from accumulation into momentum expansion"],
        "categories": ["Quantitative", "Swing Trading"], "tags": ["StatArb", "PCA", "Hidden Markov"],
        "routes": {"IND": "quant_screeners.quant_screeners_view", "US": "quant_screeners_us.quant_screeners_us_view"}, "status": "available",
    },
    {
        "id": "elliott", "name": "Elliott Wave Multi-Engine",
        "summary": "Scans for Elliott Wave setups with several detection engines. Use it to find stocks that may be at the start of an impulse wave.",
        "finds": ["Stocks with a detected Elliott Wave setup"],
        "categories": ["Pattern", "Swing Trading"], "tags": ["Elliott Wave", "Waves"],
        "routes": {"IND": "elliott_wave_screener.elliott_wave_view", "US": "elliott_wave_screener_us.elliott_wave_us_view"}, "status": "available",
    },
    {
        "id": "staircase", "name": "Staircase Breakout",
        "summary": "Finds the staircase pattern: a strong impulse leg, then a tight rest, then another step up. The stock must be above the 200 EMA, with drying volume in the rest and positive relative strength.",
        "finds": ["Stocks above the 200 EMA after an impulse of 8% or more in 20 sessions", "Tight consolidations with rising lows", "Stocks holding above the 10 and 20 EMA"],
        "categories": ["Breakout", "Pattern"], "tags": ["Staircase", "Consolidation", "Volume dry-up"],
        "routes": {"IND": "staircase.staircase_india_view", "US": "staircase.staircase_us_view"}, "status": "available",
    },
    {
        "id": "techfund", "name": "TechFund (Trend + Fundamentals)",
        "summary": "Combines the Minervini Trend Template with an RS rating and quarterly EPS and revenue growth. It is for stocks that look strong on the chart and in the numbers.",
        "finds": ["Stocks passing the Trend Template", "High relative-strength stocks", "Companies with quarterly EPS and revenue growth"],
        "categories": ["Fundamentals", "Trend Following"], "tags": ["Minervini", "EPS", "Revenue"],
        "routes": {"IND": "techfund_ind.techfund_ind_view", "US": "techfund_us.techfund_us_view"}, "status": "available",
    },
    {
        "id": "minervini", "name": "Minervini Trend Template",
        "summary": "Scores stocks against the Minervini trend template with EPS and sales growth, then labels each one Breakout, Buy Zone, Watch or Extended.",
        "finds": ["Stocks passing the trend template criteria", "Stocks in a breakout or buy zone", "Stocks with EPS and sales growth"],
        "categories": ["Trend Following", "Fundamentals"], "tags": ["Minervini", "Buy zone", "Breakout"],
        "routes": {"IND": "minervini_ind.minervini_process", "US": "minervini_us.minervini_us_process"}, "status": "available",
    },
    {
        "id": "vcp", "name": "VCP (Volatility Contraction Pattern)",
        "summary": "Finds Mark Minervini's VCP: a base with at least two shrinking pullbacks and drying-up volume. Each stock is labelled Breakout, Buy Zone, Watch, Extended or Forming.",
        "finds": ["Bases with 2 or more tightening contractions", "Volume drying up in the base", "Stocks near a breakout point"],
        "categories": ["Breakout", "Pattern"], "tags": ["VCP", "Minervini", "Base"],
        "routes": {"IND": "vcp.vcp_ind_view", "US": "vcp.vcp_us_view"}, "status": "available",
    },
    {
        "id": "rocket", "name": "Rocket Stocks (Eric Wish)",
        "summary": "Follows Eric Wish's rocket-stock approach, blending Darvas and O'Neil ideas with 10-year all-time highs, EPS and sales acceleration, a Wish PEG ratio, and green line breakout and blue dot signals.",
        "finds": ["Stocks at or near 10-year all-time highs", "Accelerating EPS and sales", "Green line breakout and blue dot signals"],
        "categories": ["Breakout", "Fundamentals"], "tags": ["Eric Wish", "All-time high", "PEG"],
        "routes": {"IND": "rocket_stocks.rocket_stocks_india", "US": "rocket_stocks.rocket_stocks"}, "status": "available",
    },
    {
        "id": "pattern", "name": "EMA Squeeze Breakout",
        "summary": "Finds stocks where the moving averages are squeezing together, which often comes before a sharp move. You can change the pattern parameters before you scan.",
        "finds": ["Stocks with tightly bunched EMAs", "Potential breakouts from a squeeze"],
        "categories": ["Pattern", "Breakout"], "tags": ["EMA squeeze", "Compression"],
        "routes": {"IND": "pattern.pattern_screener_ind", "US": "pattern.pattern_screener_us"}, "status": "available",
    },
    {
        "id": "candle", "name": "Candlestick Patterns",
        "summary": "Detects candlestick patterns on the last closed candle, on daily, weekly or monthly charts. Only patterns that score above the confidence cut-off are listed, and illiquid stocks are skipped.",
        "finds": ["Candlestick patterns on daily, weekly or monthly charts", "Higher-confidence reversal and continuation candles"],
        "categories": ["Pattern", "Swing Trading"], "tags": ["Candlesticks", "Reversal", "Multi-timeframe"],
        "routes": {"IND": "candle.candle_india", "US": "candle.candle_us"}, "status": "available",
    },
    {
        "id": "trendline", "name": "Trendline & 52-Week High Breakout",
        "summary": "Finds stocks breaking a trendline or reaching a 52-week high. Each result has a pick score and RSI so you can rank the breakouts.",
        "finds": ["Stocks breaking a falling trendline", "Stocks at a 52-week high", "Breakouts ranked by pick score"],
        "categories": ["Breakout"], "tags": ["Trendline", "52-week high"],
        "routes": {"IND": "trendline_screener.trendline_india_view", "US": "trendline_screener.trendline_us_view"}, "status": "available",
    },
    {
        "id": "ma", "name": "Moving Average Screener",
        "summary": "A rule builder for moving averages. You combine rules such as an EMA crossing above another EMA, price above an SMA, or a rising average, and it lists the stocks that match today.",
        "finds": ["Stocks with a moving-average crossover", "Price above or below chosen moving averages", "Rising or falling averages"],
        "categories": ["Trend Following"], "tags": ["EMA", "SMA", "Crossover"],
        "routes": {"IND": "ma_screener.ma_india_view", "US": "ma_screener.ma_us_view"}, "status": "available",
    },
    {
        "id": "ipo", "name": "IPO Swing Screener",
        "summary": "Swing setups among recently listed companies. It reads their short price history against the market benchmark so you can spot IPOs that are holding up.",
        "finds": ["Recently listed stocks", "IPOs holding up against the benchmark"],
        "categories": ["IPO", "Swing Trading"], "tags": ["IPO", "New listings"],
        "routes": {"IND": "ipo_screener.ipo_india_view", "US": "ipo_screener.ipo_us_view"}, "status": "available",
    },
    {
        "id": "qullamaggie", "name": "Qullamaggie",
        "summary": "Applies Kristjan Qullamaggie's criteria: a Stage 2 uptrend, high relative strength, strong EPS and revenue growth and a low-volatility base.",
        "finds": ["Price above a rising 200 SMA", "High RS percentile vs the benchmark", "EPS and revenue growth with EPS acceleration", "Tight, low-volatility bases"],
        "categories": ["Breakout", "Fundamentals"], "tags": ["Qullamaggie", "EPS growth", "Base"],
        "routes": {"IND": "qullamaggie.q_ind_view", "US": "qullamaggie.q_us_view"}, "status": "available",
    },
    {
        "id": "rsi-breakout", "name": "RSI Breakout + Leif Patterns",
        "summary": "Two scans in one page. The first finds price breakouts backed by an RSI breakout and an EMA uptrend. The second finds Leif Soreide's High Tight Flag, Low Tight Flag and Rocket Base patterns.",
        "finds": ["Price above the 20, 50 and 200 EMA with a chart pattern forming", "RSI crossing above 50 or breaking out of its own range", "High Tight Flag, Low Tight Flag and Rocket Base setups"],
        "categories": ["Breakout", "Pattern"], "tags": ["RSI", "Leif Soreide", "Flags"],
        "routes": {"IND": "rsi_breakout.rsi_breakout_ind_view", "US": "rsi_breakout.rsi_breakout_us_view"}, "status": "available",
    },
    {
        "id": "sigma-line", "name": "Sigma Line Swing",
        "summary": "Long-side swing setups from Dr. Pravin Mokashi's sigma line rules: green price bars above green tide, wave and ripple lines, entries close to the line, and a safe stop below the previous minor low.",
        "finds": ["Bullish tide, wave and ripple alignment", "Fresh, trending and pullback setups", "Entries close to the line with a defined stop"],
        "categories": ["Swing Trading", "Trend Following"], "tags": ["Sigma Line", "Tide", "Wave", "Ripple"],
        "routes": {"IND": "sigma_line.sigma_ind_view", "US": "sigma_line.sigma_us_view"}, "status": "available",
    },
    {
        "id": "launchpad", "name": "Stage 2 Structural Launchpad",
        "summary": "Looks for stocks coiled for a launch: a perfect EMA fan-out (10 above 20 above 50 above 100 above 200) with a compressed base. Strict mode adds a volume surge and a limit on distance from the 52-week high.",
        "finds": ["Perfectly stacked 10/20/50/100/200 EMAs", "Bases compressed to 10% or less", "Volume surge of 1.3x or more, within 25% of the 52-week high"],
        "categories": ["Breakout", "Trend Following"], "tags": ["EMA stack", "Compression", "Stage 2"],
        "routes": {"IND": "stage2_launchpad_india.view", "US": "stage2_launchpad_us.view"}, "status": "available",
    },
    {
        "id": "entry-scanner", "name": "Momentum Entry Scanner",
        "summary": "A strict scanner that only lists stocks passing all five entry conditions together: Stage 2 uptrend, RS percentile of 70 or more, a delivery/volume surge, positive 21-day ROC and a strong close.",
        "finds": ["Price above the 200 EMA and within 20% of the 52-week high", "Volume at 2x the 20-day average on one of the last 3 days", "Positive 21-day rate of change and a close in the top 40% of the range"],
        "categories": ["Momentum", "Swing Trading"], "tags": ["Entry", "Strict", "ROC"],
        "routes": {"IND": "momentum_scan.momentum_scanner_process", "US": "momentum_scan_us.momentum_scanner_us_process"}, "status": "available",
    },
    {
        "id": "convergence", "name": "Signal Convergence",
        "summary": "Shows stocks that appear in several of your screeners at the same time. The more screeners a stock shows up in, the higher the conviction.",
        "finds": ["Stocks flagged by multiple screeners at once", "Highest-conviction setups from your saved scan results"],
        "categories": ["Swing Trading"], "tags": ["Multi-screener", "Conviction"],
        "routes": {"IND": "convergence.signal_convergence_india_view", "US": "convergence.signal_convergence_us_view"}, "status": "available",
    },
    {
        "id": "eps", "name": "EPS Surge",
        "summary": "Identifies stocks with accelerating earnings growth and relative strength. It processes your watchlist for 25% or more year-on-year quarterly growth.",
        "finds": ["Stocks with quarterly EPS up 25% or more year on year", "Earnings growth together with relative strength"],
        "categories": ["Fundamentals"], "tags": ["EPS", "Earnings growth"],
        "routes": {"ALL": "eps.eps_screener_view"}, "status": "available",
    },
    {
        "id": "universal", "name": "Universal Stock Screener",
        "summary": "A build-your-own screener. Set filters and moving-average rules (combined with AND) and choose which columns to show in the results.",
        "finds": ["Stocks matching your own filter ranges", "Stocks matching your moving-average rules"],
        "categories": ["Swing Trading"], "tags": ["Custom", "Filters", "Moving averages"],
        "routes": {"ALL": "universal_screener.universal_view"}, "status": "available",
    },
    {
        "id": "sector", "name": "Sector Analysis",
        "summary": "Scans sectors for relative strength and 30-week moving average alignment, so you can see which sectors are leading before you pick stocks.",
        "finds": ["Sectors with strong relative strength", "Sectors above their 30-week moving average"],
        "categories": ["Trend Following", "Momentum"], "tags": ["Sectors", "30-week MA", "Relative strength"],
        "routes": {"ALL": "screener.sector_analysis_view"}, "status": "available",
    },
]


def _resolve_links(entry):
    """Return [(label, url)] for every route of an entry that exists in the running app."""
    links = []
    for market, endpoint in entry["routes"].items():
        if endpoint not in current_app.view_functions:
            continue
        try:
            links.append({"market": market, "label": MARKET_LABEL.get(market, market), "url": url_for(endpoint)})
        except Exception:
            continue
    return links


def get_hub_items():
    """Available screeners with resolved links, in default display order."""
    items = []
    for i, entry in enumerate(SCREENERS):
        if entry.get("status") != "available":
            continue
        links = _resolve_links(entry)
        if not links:
            continue
        item = dict(entry)
        item["links"] = links
        item["order"] = entry.get("order", (i + 1) * 10)
        item["primary_category"] = entry["categories"][0]
        items.append(item)
    items.sort(key=lambda s: s["order"])
    return items


def get_categories(items):
    present = {c for s in items for c in s["categories"]}
    return [c for c in CATEGORY_ORDER if c in present]
