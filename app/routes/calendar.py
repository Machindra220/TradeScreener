from flask import Blueprint, render_template, request
from flask_login import login_required, current_user
from app.models import Trade
from collections import defaultdict
from datetime import datetime, timedelta

calendar_bp = Blueprint('calendar', __name__)

@calendar_bp.route('/calendar')
@login_required
def calendar_view():
    today = datetime.today()
    # Get month/year from args or default to today
    month = int(request.args.get("month", today.month))
    year = int(request.args.get("year", today.year))

    # All trades (closed and open): P&L is booked on the date of each sale
    trades = Trade.query.filter_by(user_id=current_user.id).all()

    # Structure: { "YYYY-MM-DD": {"total_pnl": 0.0, "trades": [{"stock_name": "AAPL", "pnl": 50.0, "id": 1}, ...]} }
    daily_data = defaultdict(lambda: {"total_pnl": 0.0, "inr": 0.0, "usd": 0.0, "trades": []})

    for trade in trades:
        total_qty = sum(e.quantity for e in trade.entries)
        if not total_qty:
            continue
        avg_entry = sum(e.quantity * e.price for e in trade.entries) / total_qty
        per_day = defaultdict(float)
        for x in trade.exits:
            if x.date and x.date.month == month and x.date.year == year:
                per_day[x.date.strftime("%Y-%m-%d")] += (x.price - avg_entry) * x.quantity
        for date_str, pnl in per_day.items():
            pnl = round(pnl, 2)
            is_us = (trade.market or "India") == "US"
            daily_data[date_str]["usd" if is_us else "inr"] += pnl      # never add rupees and dollars together
            daily_data[date_str]["total_pnl"] += pnl
            daily_data[date_str]["trades"].append({
                "stock_name": trade.stock_name,
                "pnl": pnl,
                "market": "US" if is_us else "India",
                "id": trade.id
            })

    return render_template("calendar.html",
                           month=month,
                           year=year,
                           today=today,
                           daily_pnl=daily_data,
                           datetime=datetime,
                           timedelta=timedelta)