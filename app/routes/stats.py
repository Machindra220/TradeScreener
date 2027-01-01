from flask import Blueprint, render_template, request, redirect, url_for
from flask_login import login_required, current_user
from datetime import date, datetime, timedelta
from collections import defaultdict
from app.models import Trade, TradeEntry, TradeExit, Account, CashFlow, FeeTrueUp
from app.account_perf import build_account_performance
from app import cache

from app.routes.stats_helpers import (
    calculate_realized_pnl, is_win, holding_days,
    get_equity_curve, realized_exit_events, get_stock_stats,
    max_drawdown_trade, r_multiple, custom_range_from_args, custom_range_label
)



def _stats_version():
    return cache.get('stats_ver') or 0


def _cache_key(user_id, filter_range, market, custom=None):
    # Version is bumped whenever any trade/entry/exit changes (see models.py)
    extra = f":{custom[0]}:{custom[1]}" if custom else ""
    return f"stats:{_stats_version()}:{user_id}:{filter_range}:{market}{extra}"


stats_bp = Blueprint('stats', __name__, template_folder='../templates')
#stats Route
@stats_bp.route('/')
@login_required
def stats_dashboard():
    filter_range = request.args.get('range', 'all_time')
    market = request.args.get('market', 'India')
    custom = custom_range_from_args(request.args)      # (start, end) when a from/to date is given
    if custom:
        filter_range = 'custom'
    elif filter_range == 'custom':
        filter_range = 'all_time'                       # ?range=custom with no valid dates
    if market not in ('India', 'US'):
        market = 'India'
    currency = '$' if market == 'US' else '₹'

    # Check whether user has any US closed trades at all (for tab visibility)
    has_us_trades = Trade.query.filter_by(
        user_id=current_user.id, status='Closed'
    ).filter(Trade.market == 'US').first() is not None

    cache_key = _cache_key(current_user.id, filter_range, market, custom)
    cached_data = cache.get(cache_key)
    if cached_data:
        return render_template('stats_dashboard.html', **cached_data)

    today = date.today()
    end_date = None
    if filter_range == 'custom':
        start_date, end_date = custom
    elif filter_range == 'last_7_days':
        start_date = today - timedelta(days=6)   # today + previous 6 = 7 days
    elif filter_range == 'last_30_days':
        start_date = today - timedelta(days=29)
    elif filter_range == 'last_90_days':
        start_date = today - timedelta(days=89)
    elif filter_range == 'ytd':
        start_date = date(today.year, 1, 1)
    elif filter_range == 'last_year':
        start_date = date(today.year - 1, 1, 1)
        end_date = date(today.year - 1, 12, 31)
    else:
        start_date = None

    all_trades = Trade.query.filter_by(user_id=current_user.id).all()

    # Filter by market first
    trades = [t for t in all_trades if (t.market or 'India') == market]

    if start_date or end_date:
        def _in_range(d):
            return d is not None and (start_date is None or d >= start_date) and (end_date is None or d <= end_date)
        trades = [
            t for t in trades
            if (t.status == "Closed" and _in_range(t.exit_date)) or (t.status == "Open" and _in_range(t.entry_date))
        ]

    closed_trades = [t for t in trades if t.status == "Closed"]
    open_trades = [t for t in trades if t.status == "Open"]
    win_trades = [t for t in closed_trades if is_win(t)]
    loss_trades = [t for t in closed_trades if not is_win(t)]

    closed_pnl = sum(calculate_realized_pnl(t) for t in closed_trades)  # per-trade stats basis
    win_rate = round((len(win_trades) / len(closed_trades)) * 100, 2) if closed_trades else 0
    expectancy = round(closed_pnl / len(closed_trades), 2) if closed_trades else 0
    gross_profit = sum(calculate_realized_pnl(t) for t in win_trades)
    gross_loss = sum(calculate_realized_pnl(t) for t in loss_trades)
    if gross_loss < 0:
        profit_factor = round(gross_profit / abs(gross_loss), 2)
    elif gross_profit > 0:
        profit_factor = 999  # all wins, no losses
    else:
        profit_factor = 0
    avg_win_hold = round(sum(holding_days(t) for t in win_trades) / len(win_trades), 1) if win_trades else 0
    avg_loss_hold = round(sum(holding_days(t) for t in loss_trades) / len(loss_trades), 1) if loss_trades else 0
    avg_win = round(sum(calculate_realized_pnl(t) for t in win_trades) / len(win_trades), 2) if win_trades else 0
    avg_loss = round(sum(calculate_realized_pnl(t) for t in loss_trades) / len(loss_trades), 2) if loss_trades else 0
# New drawdown metrics
    avg_drawdown = round(sum(max_drawdown_trade(t) for t in closed_trades) / len(closed_trades), 2) if closed_trades else 0
    avg_r_multiple = round(sum(r_multiple(t) for t in closed_trades) / len(closed_trades), 2) if closed_trades else 0


    win_streak = loss_streak = 0
    current_streak = 0
    last_was_win = None
    for t in sorted(closed_trades, key=lambda x: x.exit_date or date.min):
        result = is_win(t)
        if result == last_was_win:
            current_streak += 1
        else:
            current_streak = 1
        last_was_win = result
        if result:
            win_streak = max(win_streak, current_streak)
        else:
            loss_streak = max(loss_streak, current_streak)

    closed_entries = [e for t in closed_trades for e in t.entries]
    closed_exits   = [x for t in closed_trades for x in t.exits]
    # Avg invested per closed trade (entry cost)
    avg_daily_vol = round(
        sum(e.quantity * e.price for e in closed_entries) / len(closed_trades), 2
    ) if closed_trades else 0
    # Avg shares per entry ticket
    avg_size = round(
        sum(e.quantity for e in closed_entries) / len(closed_entries), 1
    ) if closed_entries else 0
    most_traded_stats, most_profitable_stats = get_stock_stats(closed_trades, limit=20) # Most Traded and Most Profitable stocks

    # 📊 Realized P&L is booked on the date of each SALE (closed trades and partial
    # exits of still-open trades), straight from the live entries/exits.
    market_trades = [t for t in all_trades if (t.market or 'India') == market]
    events = [
        (d, p) for d, p in realized_exit_events(market_trades)
        if (start_date is None or d >= start_date) and (end_date is None or d <= end_date)
    ]
    equity_curve, max_drawdown = get_equity_curve(events)
    # Headline = every sale in the selected range (same basis as the bars)
    realized_pnl = round(sum(p for _, p in events), 2)

    # Daily: days that had sales (weekends/holidays skipped), last 15
    daily_pnl = defaultdict(float)
    for d, p in events:
        daily_pnl[d] += p
    trade_bars = [{"date": d.strftime("%d-%b-%Y"), "pnl": round(daily_pnl[d], 2)}
                  for d in sorted(daily_pnl)[-15:]]

    # Weekly: last 12 calendar weeks ending this week, empty weeks = 0
    weekly_pnl = defaultdict(float)
    for d, p in events:
        weekly_pnl[d - timedelta(days=d.weekday())] += p
    anchor = min(end_date, today) if (filter_range == 'custom' and end_date) else today   # custom range: bars end at its last day
    this_monday = anchor - timedelta(days=anchor.weekday())
    weekly_bars = []
    for i in range(11, -1, -1):
        w = this_monday - timedelta(weeks=i)
        weekly_bars.append({"week": w.strftime("Week of %d %b %Y"), "pnl": round(weekly_pnl.get(w, 0.0), 2)})

    # Monthly: last 12 calendar months ending this month, empty months = 0
    monthly_pnl = defaultdict(float)
    for d, p in events:
        monthly_pnl[(d.year, d.month)] += p
    monthly_bars = []
    y, m = anchor.year, anchor.month
    months = []
    for _ in range(12):
        months.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    for (y, m) in reversed(months):
        monthly_bars.append({"month": date(y, m, 1).strftime("%b %Y"), "pnl": round(monthly_pnl.get((y, m), 0.0), 2)})

    # Account performance (realized only; open-trade unrealized P&L never included)
    account = Account.query.filter_by(user_id=current_user.id, market=market).first()
    account_perf = build_account_performance(
        account,
        CashFlow.query.filter_by(user_id=current_user.id, market=market).all() if account else [],
        market_trades,
        trueups=FeeTrueUp.query.filter_by(user_id=current_user.id, market=market).all() if account else [])

    context = {
        'account_perf': account_perf,
        'realized_pnl': realized_pnl,
        'open_trades': len(open_trades),
        'closed_trades': len(closed_trades),
        'win_rate': win_rate,
        'expectancy': expectancy,
        'profit_factor': profit_factor,
        'avg_win_hold': avg_win_hold,
        'avg_loss_hold': avg_loss_hold,
        'avg_win': avg_win,
        'avg_loss': avg_loss,
        'avg_drawdown': avg_drawdown,
        'avg_r_multiple': avg_r_multiple,
        'win_streak': win_streak,
        'loss_streak': loss_streak,
        'avg_daily_vol': avg_daily_vol,
        'avg_size': avg_size,
        'max_drawdown': max_drawdown,
        'stock_stats': most_traded_stats,
        'most_profitable_stats': most_profitable_stats,
        'equity_curve': equity_curve,
        'trade_bars': trade_bars,
        'weekly_bars': weekly_bars,
        'monthly_bars': monthly_bars,
        'last_computed': datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        'market': market,
        'currency': currency,
        'has_us_trades': has_us_trades,
        'filter_range': filter_range,
        'custom_from': custom[0].isoformat() if custom and custom[0] else '',
        'custom_to': custom[1].isoformat() if custom and custom[1] else '',
        'range_label': custom_range_label(*custom) if custom else filter_range.replace('_', ' ').title(),
    }

    cache.set(cache_key, context, timeout=300)  # Cache for 5 minutes
    return render_template('stats_dashboard.html', **context)


@stats_bp.route('/refresh')
@login_required
def refresh_stats():
    filter_range = request.args.get('range', 'all_time')
    market = request.args.get('market', 'India')
    custom = custom_range_from_args(request.args)
    if custom:
        filter_range = 'custom'
    cache_key = _cache_key(current_user.id, filter_range, market, custom)
    cache.delete(cache_key)
    return redirect(url_for('stats.stats_dashboard', range=filter_range, market=market,
                            date_from=request.args.get('date_from') if custom else None,
                            date_to=request.args.get('date_to') if custom else None))
