# stats_helpers.py

def calculate_realized_pnl(trade):
    total_entry_qty = sum(e.quantity for e in trade.entries)
    if total_entry_qty == 0:
        return 0
    avg_entry = sum(e.quantity * e.price for e in trade.entries) / total_entry_qty
    total_exit_qty = sum(x.quantity for x in trade.exits)
    exit_proceeds  = sum(x.quantity * x.price for x in trade.exits)
    return round(exit_proceeds - avg_entry * total_exit_qty, 2)

def is_win(trade):
    return calculate_realized_pnl(trade) > 0

def holding_days(trade):
    if trade.entry_date and trade.exit_date:
        return (trade.exit_date - trade.entry_date).days
    return 0

def realized_exit_events(trades):
    """
    One (exit_date, pnl) event per sale, for closed AND open trades.
    P&L of a sale = (sell price - weighted avg buy price) * qty, booked on that
    sale's own date. Always derived from the live entries/exits, so edits show up.
    """
    events = []
    for t in trades:
        total_qty = sum(e.quantity for e in t.entries)
        if not total_qty:
            continue
        avg_entry = sum(e.quantity * e.price for e in t.entries) / total_qty
        for x in t.exits:
            if x.date:
                events.append((x.date, (x.price - avg_entry) * x.quantity))
    events.sort(key=lambda ev: ev[0])
    return events


def get_equity_curve(events):
    """events: list of (date, pnl) from realized_exit_events (date-sorted)."""
    equity = 0
    peak = 0
    max_drawdown_pct = 0
    by_date = {}
    for d, pnl in events:
        by_date[d] = by_date.get(d, 0) + pnl
    curve = []
    for d in sorted(by_date):
        equity += by_date[d]
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown_pct = max(max_drawdown_pct, round(((peak - equity) / peak) * 100, 2))
        curve.append({'date': d.strftime('%d-%m-%Y'), 'value': round(equity, 2)})
    return curve, max_drawdown_pct

def get_stock_stats(trades, limit=20):
    stats = {}
    for t in trades:
        pnl = calculate_realized_pnl(t)
        stock = t.stock_name.upper()
        if stock not in stats:
            stats[stock] = {'count': 0, 'pnl': 0}
        stats[stock]['count'] += 1
        stats[stock]['pnl'] += pnl

    # Sort by trade count (most traded)
    most_traded = dict(sorted(stats.items(), key=lambda x: x[1]['count'], reverse=True)[:limit])

    # Sort by total P&L (most profitable)
    most_profitable = dict(sorted(stats.items(), key=lambda x: x[1]['pnl'], reverse=True)[:limit])

    return most_traded, most_profitable

def max_drawdown_trade(trade):
    """Worst exit price vs weighted avg entry, expressed as %."""
    if not trade.entries or not trade.exits:
        return 0
    total_qty = sum(e.quantity for e in trade.entries)
    avg_entry = sum(e.quantity * e.price for e in trade.entries) / total_qty if total_qty else 0
    min_exit  = min(x.price for x in trade.exits)
    return round((min_exit - avg_entry) / avg_entry * 100, 2) if avg_entry else 0



def r_multiple(trade, risk_per_share=None):
    """R-multiple using weighted avg entry and weighted avg exit prices."""
    if not trade.entries or not trade.exits:
        return 0
    total_entry_qty = sum(e.quantity for e in trade.entries)
    avg_entry = sum(e.quantity * e.price for e in trade.entries) / total_entry_qty if total_entry_qty else 0
    total_exit_qty = sum(x.quantity for x in trade.exits)
    avg_exit  = sum(x.quantity * x.price for x in trade.exits) / total_exit_qty if total_exit_qty else 0
    if risk_per_share:
        risk = risk_per_share
    elif getattr(trade, 'stop_loss', None):
        risk = avg_entry - float(trade.stop_loss)
    else:
        risk = 0.04 * avg_entry
    reward = avg_exit - avg_entry
    return round(reward / risk, 2) if risk else 0


def custom_range_from_args(args):
    """Custom date range from ?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD.

    Returns (start, end) as dates (either may be None), or None when neither is a valid date.
    Bad dates are ignored; if the two are reversed they are swapped.
    """
    from datetime import datetime as _dt

    def _parse(v):
        try:
            return _dt.strptime((v or '').strip(), '%Y-%m-%d').date()
        except ValueError:
            return None

    start, end = _parse(args.get('date_from')), _parse(args.get('date_to'))
    if start is None and end is None:
        return None
    if start and end and start > end:
        start, end = end, start
    return start, end


def custom_range_label(start, end):
    fmt = lambda d: d.strftime('%d %b %Y')
    if start and end:
        return f"{fmt(start)} – {fmt(end)}"
    return f"From {fmt(start)}" if start else f"Up to {fmt(end)}"
