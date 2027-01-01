"""
Account performance (per market): account value, total gain %, time-weighted return,
YTD and drawdown.

Account value = starting capital + net deposits/withdrawals + REALIZED P&L (every sale,
open trades' unrealized P&L is never included) - estimated fees.
Fees are estimated automatically from the account's fee profile for every buy and sell,
so the user never types fees trade by trade.
"""
from collections import defaultdict
from datetime import date

# Approximate statutory charges + typical broker plans. Estimates only: the user can
# pick one in Account settings, or edit the numbers.
FEE_PRESETS = {
    'none': {
        'label': 'No fees (gross)', 'buy_fee_pct': 0.0, 'sell_fee_pct': 0.0,
        'buy_flat_fee': 0.0, 'sell_flat_fee': 0.0},
    'in_delivery_zero': {
        'label': 'India delivery - zero-brokerage broker',
        # buy: STT 0.1 + exch 0.00297 + SEBI 0.0001 + stamp 0.015 + GST on exch/SEBI
        'buy_fee_pct': 0.1181, 'sell_fee_pct': 0.1036,
        'buy_flat_fee': 0.0, 'sell_flat_fee': 15.34},   # DP charge (incl. GST) per sell
    # Dhan equity delivery (dhan.co/pricing, checked 26-Dec-2026), NSE rates, retail account.
    'in_dhan_delivery': {
        'label': 'India delivery - Dhan (zero brokerage)',
        # buy: STT 0.1 + NSE 0.0030699 + SEBI 0.0001 + 18% GST on those two + stamp 0.015
        # sell: same without stamp duty; DP Rs 12.50 + 18% GST = 14.75 per sell (one ISIN)
        'buy_fee_pct': 0.1187, 'sell_fee_pct': 0.1037,
        'buy_flat_fee': 0.0, 'sell_flat_fee': 14.75},
    'in_delivery_flat20': {
        'label': 'India delivery - Rs 20 per order broker',
        'buy_fee_pct': 0.1181, 'sell_fee_pct': 0.1036,
        'buy_flat_fee': 23.6, 'sell_flat_fee': 38.94},  # 20 + GST; sell adds DP 15.34
    'us_commission_free': {
        'label': 'US - commission-free broker',
        'buy_fee_pct': 0.0, 'sell_fee_pct': 0.003,       # SEC + FINRA TAF approx
        'buy_flat_fee': 0.0, 'sell_flat_fee': 0.0},
    # INDmoney US stocks (indmoney.com/pricing, checked 26-Dec-2026). Percent only: the
    # per-order cap (Plan A $25, Plan B $10) and Plan B's $0.60 minimum are not modelled.
    # Forex markup / bank remittance charges are not trade fees and are not included.
    'us_indmoney_plan_a': {
        'label': 'US - INDmoney Plan A (0.25%, max $25)',
        # brokerage 0.25 + 18% GST = 0.295, + IFSCA turnover 0.005 (incl. GST); sell adds SEC 0.00206
        'buy_fee_pct': 0.3, 'sell_fee_pct': 0.30206,
        'buy_flat_fee': 0.0, 'sell_flat_fee': 0.0},
    'us_indmoney_plan_b': {
        'label': 'US - INDmoney Plan B (0.10%, $0.60-$10)',
        # brokerage 0.10 + 18% GST = 0.118, + IFSCA 0.005 = 0.123; sell adds SEC 0.00206
        'buy_fee_pct': 0.123, 'sell_fee_pct': 0.12506,
        'buy_flat_fee': 0.0, 'sell_flat_fee': 0.0},
}


def estimate_fees(account, trades):
    """[(date, fee)] - one fee per buy/sell record, from the account's fee profile."""
    if not account or not account.fees_enabled:
        return []
    out = []
    for t in trades:
        for e in t.entries:
            if e.date:
                out.append((e.date, e.quantity * e.price * account.buy_fee_pct / 100.0
                            + account.buy_flat_fee))
        for x in t.exits:
            if x.date:
                out.append((x.date, x.quantity * x.price * account.sell_fee_pct / 100.0
                            + account.sell_flat_fee))
    return out


def _sale_events(trades):
    """(date, gross P&L) per sale: (sell price - weighted avg buy price) * qty."""
    ev = []
    for t in trades:
        q = sum(e.quantity for e in t.entries)
        if not q:
            continue
        avg = sum(e.quantity * e.price for e in t.entries) / q
        for x in t.exits:
            if x.date:
                ev.append((x.date, (x.price - avg) * x.quantity))
    return ev


def build_account_performance(account, cashflows, trades, today=None, trueups=()):
    """
    Returns a dict of metrics + curve, or None when the account isn't set up.
    trades: this user's trades for this market (any status).
    """
    if account is None:
        return None
    today = today or date.today()
    start = account.start_date

    pnl_by_day = defaultdict(float)     # gross sale P&L minus fees, by date
    fees_total = 0.0
    gross_total = 0.0
    for d, p in _sale_events(trades):
        if d >= start:
            pnl_by_day[d] += p
            gross_total += p
    for d, f in estimate_fees(account, trades):
        if d >= start:
            pnl_by_day[d] -= f
            fees_total += f
    # Period true-ups: actual charges replace the estimate for that period. The difference
    # (actual - estimated) is booked on the period's last day.
    estimates = [(d, f) for d, f in estimate_fees(account, trades) if d >= start]
    trueup_rows = []
    for tu in sorted(trueups, key=lambda x: x.period_start):
        est = sum(f for d, f in estimates if tu.period_start <= d <= tu.period_end)
        adj = tu.actual_fees - est
        if tu.period_end >= start:
            pnl_by_day[tu.period_end] -= adj
            fees_total += adj
        trueup_rows.append({'id': tu.id, 'start': tu.period_start, 'end': tu.period_end,
                            'estimated': round(est, 2), 'actual': round(tu.actual_fees, 2),
                            'adjustment': round(adj, 2), 'note': tu.note or ''})
    flow_by_day = defaultdict(float)
    for cf in cashflows:
        if cf.date >= start:
            flow_by_day[cf.date] += cf.amount

    days = sorted(set(pnl_by_day) | set(flow_by_day) | {start})
    value = account.starting_capital          # value after the day's flows
    index = 1.0                               # time-weighted growth index
    peak, max_dd = 1.0, 0.0
    deposited = account.starting_capital
    curve = [{'date': start.strftime('%d-%m-%Y'), 'value': round(value, 2), 'twr': 0.0}]
    first_of_year = date(today.year, 1, 1)
    last_index_before_year = 1.0

    for d in days:
        if d == start and not pnl_by_day.get(d) and not flow_by_day.get(d):
            continue
        before_flow = value + pnl_by_day.get(d, 0.0)       # P&L first, then the cash flow
        if value > 0:
            index *= before_flow / value
        value = before_flow + flow_by_day.get(d, 0.0)
        deposited += flow_by_day.get(d, 0.0)
        if d < first_of_year:
            last_index_before_year = index
        peak = max(peak, index)
        max_dd = max(max_dd, (peak - index) / peak * 100.0 if peak else 0.0)
        curve.append({'date': d.strftime('%d-%m-%Y'), 'value': round(value, 2),
                      'twr': round((index - 1) * 100, 2)})

    base = last_index_before_year if start < first_of_year else 1.0
    gain = value - deposited
    return {
        'account_value': round(value, 2),
        'net_invested': round(deposited, 2),
        'gain': round(gain, 2),
        'gain_pct': round(gain / deposited * 100, 2) if deposited else 0.0,
        'twr_pct': round((index - 1) * 100, 2),
        'ytd_pct': round((index / base - 1) * 100, 2) if base else 0.0,
        'max_drawdown_pct': round(max_dd, 2),
        'gross_pnl': round(gross_total, 2),
        'fees_total': round(fees_total, 2),
        'fees_enabled': bool(account.fees_enabled),
        'starting_capital': account.starting_capital,
        'start_date': start.strftime('%d-%b-%Y'),
        'curve': curve,
        'trueups': trueup_rows,
    }
