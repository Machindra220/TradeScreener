from flask import Flask, render_template, request, Response, send_file
from db import connect_db
from flask import redirect
from datetime import datetime
from collections import defaultdict
import csv
from io import StringIO, BytesIO
import pandas as pd
from decimal import Decimal

app = Flask(__name__)

# Home Page
@app.route('/')
def home():
    return render_template('home.html')

# Trades Page: Add new trade + show saved trades
@app.route('/trades', methods=['GET', 'POST'])
def trades():
    message = ""

    if request.method == 'POST':
        # Get form data
        stock_name = request.form['stock_name']
        quantity = int(request.form['quantity'])
        entry_price = float(request.form['entry_price'])
        entry_date = request.form['entry_date']
        entry_note = request.form['entry_note']
        invested_amount = quantity * entry_price

        # Save to database
        try:
            conn = connect_db()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO trades (stock_name, quantity, entry_price, invested_amount, entry_date, entry_note)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (stock_name, quantity, entry_price, invested_amount, entry_date, entry_note))
            conn.commit()
            conn.close()
            message = "Trade added successfully!"
        except Exception as e:
            message = f"Error: {e}"

    # Fetch trades that are still open or partially exited
    conn = connect_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, stock_name, quantity, entry_price, invested_amount,
               entry_date, entry_note, exit_price, exit_quantity
        FROM trades
        WHERE exit_date IS NULL OR exit_quantity < quantity
        ORDER BY entry_date DESC;
    """)
    raw_trades = cursor.fetchall()
    conn.close()

    # Process trades to calculate remaining quantity, adjusted invested amount, and profit/loss
    trades = []
    for trade in raw_trades:
        (id, stock_name, quantity, entry_price, invested_amount,
         entry_date, entry_note, exit_price, exit_quantity) = trade

        remaining_qty = quantity - (exit_quantity or 0)
        adjusted_invested = remaining_qty * entry_price

        # Profit/loss for exited portion
        if exit_price and exit_quantity:
            pnl = (exit_price - entry_price) * exit_quantity
        else:
            pnl = None

        trades.append({
            'id': id,
            'stock_name': stock_name,
            'remaining_qty': remaining_qty,
            'entry_price': entry_price,
            'invested_amount': adjusted_invested,
            'entry_date': entry_date,
            'entry_note': entry_note,
            'pnl': pnl
        })

    return render_template('trades.html', message=message, trades=trades)

# History Page, closed trades in one place, journal notes, exit details, and profit/loss, 
# optionally filter by stock, date, or performance
@app.route('/history')
def history():
    # Get filters and sort options from query parameters
    stock_filter = request.args.get('stock', '')
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    sort_by = request.args.get('sort', 'date_desc')

    conn = connect_db()
    cursor = conn.cursor()

    # Base query
    query = """
        SELECT stock_name, quantity, entry_price, entry_date,
               exit_price, exit_quantity, exit_date, journal
        FROM trades
        WHERE exit_price IS NOT NULL AND exit_quantity IS NOT NULL
    """
    filters = []
    params = []

    # Apply filters
    if stock_filter:
        filters.append("stock_name LIKE %s")
        params.append(f"%{stock_filter}%")
    if start_date:
        filters.append("exit_date >= %s")
        params.append(start_date)
    if end_date:
        filters.append("exit_date <= %s")
        params.append(end_date)

    if filters:
        query += " AND " + " AND ".join(filters)

    # Apply sorting
    sort_map = {
        'pnl_desc': '(exit_price - entry_price) * exit_quantity DESC',
        'pnl_asc': '(exit_price - entry_price) * exit_quantity ASC',
        'date_desc': 'exit_date DESC',
        'date_asc': 'exit_date ASC'
    }
    query += f" ORDER BY {sort_map.get(sort_by, 'exit_date DESC')}"

    # Execute query
    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()

    # Prepare trade data and chart summary
    trades = []
    chart_data = defaultdict(Decimal)

    for row in rows:
        stock_name, quantity, entry_price, entry_date, exit_price, exit_quantity, exit_date, journal = row
        pnl = (exit_price - entry_price) * exit_quantity
        trades.append({
            'stock_name': stock_name,
            'quantity': quantity,
            'entry_price': float(entry_price),
            'entry_date': entry_date,
            'exit_price': float(exit_price),
            'exit_quantity': exit_quantity,
            'exit_date': exit_date,
            'journal': journal,
            'pnl': float(pnl)
        })
        chart_data[stock_name] += pnl

    stock_names = list(chart_data.keys())
    stock_pnls = [float(chart_data[s]) for s in stock_names]

    return render_template('history.html',
                           trades=trades,
                           stock_filter=stock_filter,
                           start_date=start_date,
                           end_date=end_date,
                           sort_by=sort_by,
                           stock_names=stock_names,
                           stock_pnls=stock_pnls)

# Export CSV Option
@app.route('/export-history')
def export_history():
    page = int(request.args.get('page', 1))
    per_page = 10
    offset = (page - 1) * per_page
    stock_filter = request.args.get('stock', '')
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    sort_by = request.args.get('sort', 'date_desc')

    conn = connect_db()
    cursor = conn.cursor()

    query = """
        SELECT stock_name, quantity, entry_price, entry_date,
               exit_price, exit_quantity, exit_date, journal
        FROM trades
        WHERE exit_price IS NOT NULL AND exit_quantity IS NOT NULL
    """
    filters = []
    params = []

    if stock_filter:
        filters.append("stock_name LIKE %s")
        params.append(f"%{stock_filter}%")
    if start_date:
        filters.append("exit_date >= %s")
        params.append(start_date)
    if end_date:
        filters.append("exit_date <= %s")
        params.append(end_date)

    if filters:
        query += " AND " + " AND ".join(filters)

    sort_map = {
        'pnl_desc': '(exit_price - entry_price) * exit_quantity DESC',
        'pnl_asc': '(exit_price - entry_price) * exit_quantity ASC',
        'date_desc': 'exit_date DESC',
        'date_asc': 'exit_date ASC'
    }
    query += f" ORDER BY {sort_map.get(sort_by, 'exit_date DESC')}"

    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()

    # Create CSV in memory
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['Stock', 'Quantity', 'Entry Price', 'Entry Date',
                     'Exit Price', 'Exit Quantity', 'Exit Date', 'P&L', 'Journal'])

    for row in rows:
        stock_name, quantity, entry_price, entry_date, exit_price, exit_quantity, exit_date, journal = row
        pnl = (exit_price - entry_price) * exit_quantity
        writer.writerow([stock_name, quantity, entry_price, entry_date,
                         exit_price, exit_quantity, exit_date, round(pnl, 2), journal])

    output.seek(0)
    return Response(output.getvalue(), mimetype='text/csv',
                    headers={"Content-Disposition": "attachment;filename=trade_history.csv"})

# Watchlist Page
@app.route('/watchlist')
def watchlist():
    conn = connect_db()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT id, stock_name, target_price, notes, created_at
        FROM watchlist
        ORDER BY created_at DESC
    """)
    rows = cursor.fetchall()
    conn.close()

    watchlist = []
    for row in rows:
        wid, stock_name, target_price, notes, created_at = row
        watchlist.append({
            'id': wid,
            'stock_name': stock_name,
            'target_price': float(target_price) if target_price else None,
            'notes': notes,
            'created_at': created_at.strftime('%Y-%m-%d %H:%M')
        })

    return render_template('watchlist.html', watchlist=watchlist)

# Add Entry to Watchlist form
@app.route('/add-to-watchlist', methods=['GET', 'POST'])
def add_to_watchlist():
    if request.method == 'POST':
        stock_name = request.form['stock_name'].strip().upper()
        target_price = request.form.get('target_price')
        notes = request.form.get('notes', '')

        conn = connect_db()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO watchlist (stock_name, target_price, notes)
            VALUES (%s, %s, %s)
        """, (stock_name, float(target_price) if target_price else None, notes))
        conn.commit()
        conn.close()

        return redirect('/watchlist')

    return render_template('add_to_watchlist.html')

# Remove Entry from Watchlist 
@app.route('/remove-from-watchlist', methods=['POST'])
def remove_from_watchlist():
    wid = request.form['id']
    conn = connect_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM watchlist WHERE id = %s", (wid,))
    conn.commit()
    conn.close()
    return redirect('/watchlist')

# Export Excel from Watchlist
@app.route('/export-watchlist-excel')
def export_watchlist_excel():
    conn = connect_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT stock_name, target_price, notes, created_at
        FROM watchlist
        ORDER BY created_at DESC
    """)
    rows = cursor.fetchall()
    conn.close()

    df = pd.DataFrame(rows, columns=['Stock', 'Target Price', 'Notes', 'Added On'])

    output = BytesIO()
    with pd.ExcelWriter(output, engine='xlsxwriter') as writer:
        df.to_excel(writer, index=False, sheet_name='Watchlist')
    output.seek(0)

    return send_file(output, download_name='watchlist.xlsx', as_attachment=True)

# Resources Page route
@app.route('/resources')
def show_resources():
    keyword = request.args.get('search', '').strip().lower()
    category_filter = request.args.get('category', '')

    conn = connect_db()
    cursor = conn.cursor()
    query = "SELECT id, title, url, category, description, created_at FROM resources WHERE 1=1"
    params = []

    if keyword:
        query += " AND (LOWER(title) LIKE %s OR LOWER(description) LIKE %s)"
        params += [f"%{keyword}%", f"%{keyword}%"]

    if category_filter:
        query += " AND category = %s"
        params.append(category_filter)

    query += " ORDER BY created_at DESC"
    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()

    resources = [{
        'id': r[0], 'title': r[1], 'url': r[2], 'category': r[3],
        'description': r[4], 'created_at': r[5].strftime('%Y-%m-%d')
    } for r in rows]

    categories = ['Analysis', 'News', 'Education', 'Tools', 'Research', 'Broker']
    return render_template('resources.html', resources=resources,
                           search=keyword, category_filter=category_filter,
                           categories=categories)

# Add Resources form
@app.route('/add-resource', methods=['GET', 'POST'])
def add_resource():
    categories = ['Analysis', 'News', 'Education', 'Tools', 'Research', 'Broker']

    if request.method == 'POST':
        title = request.form['title'].strip()
        url = request.form['url'].strip()
        category = request.form['category']
        description = request.form.get('description', '')

        conn = connect_db()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO resources (title, url, category, description)
            VALUES (%s, %s, %s, %s)
        """, (title, url, category, description))
        conn.commit()
        conn.close()

        return redirect('/resources')

    return render_template('add_resource.html', categories=categories)

# Calendar Route 
@app.route('/calendar')
def calendar_view():
    from datetime import datetime, timedelta
    from collections import defaultdict
    from decimal import Decimal

    conn = connect_db()
    cursor = conn.cursor()

    # Fetch trades with exit info
    cursor.execute("""
        SELECT exit_date, (exit_price - entry_price) * exit_quantity AS pnl, journal
        FROM trades
        WHERE exit_price IS NOT NULL AND exit_quantity IS NOT NULL
    """)
    rows = cursor.fetchall()
    conn.close()

    # Aggregate daily P&L
    daily_pnl = defaultdict(lambda: {'pnl': Decimal('0.00'), 'notes': []})
    for exit_date, pnl, journal in rows:
        if exit_date:
            date_str = exit_date.strftime('%Y-%m-%d')
            daily_pnl[date_str]['pnl'] += pnl
            if journal:
                daily_pnl[date_str]['notes'].append(journal)

    # Aggregation helpers
    today = datetime.today().date()  # Convert to date object


    def filter_by_range(rows, start_date):
        return [r for r in rows if r[0] and r[0] >= start_date]

    # Monthly total
    month_start = today.replace(day=1)
    monthly_total = sum(r[1] for r in filter_by_range(rows, month_start))

    # Last 3 months
    three_months_ago = today - timedelta(days=90)
    three_months_total = sum(r[1] for r in filter_by_range(rows, three_months_ago))

    # Current quarter
    quarter_month = ((today.month - 1) // 3) * 3 + 1
    quarter_start = today.replace(month=quarter_month, day=1)
    quarter_total = sum(r[1] for r in filter_by_range(rows, quarter_start))

    # Current year
    year_start = today.replace(month=1, day=1)
    year_total = sum(r[1] for r in filter_by_range(rows, year_start))

    return render_template('calendar.html',
                           daily_pnl=daily_pnl,
                           monthly_total=monthly_total,
                           three_months_total=three_months_total,
                           quarter_total=quarter_total,
                           year_total=year_total)

# Calendar List Route
@app.route('/calendar/list')
def calendar_list():
    conn = connect_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT exit_date, stock_name, (exit_price - entry_price) * exit_quantity AS pnl, journal
        FROM trades
        WHERE exit_price IS NOT NULL AND exit_quantity IS NOT NULL
        ORDER BY exit_date DESC
    """)
    rows = cursor.fetchall()
    conn.close()

    trades = [{
        'date': r[0].strftime('%Y-%m-%d'),
        'stock': r[1],
        'pnl': float(r[2]),
        'journal': r[3]
    } for r in rows]

    return render_template('calendar_list.html', trades=trades)



# Dashboard Page
@app.route('/dashboard')
def dashboard():
    conn = connect_db()
    cursor = conn.cursor()

    # Metrics
    cursor.execute("SELECT COUNT(*) FROM trades")
    total_trades = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM trades WHERE exit_date IS NULL OR exit_quantity < quantity")
    open_trades = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM trades WHERE exit_quantity = quantity")
    closed_trades = cursor.fetchone()[0]

    cursor.execute("SELECT SUM(entry_price * (quantity - COALESCE(exit_quantity, 0))) FROM trades WHERE exit_quantity IS NULL OR exit_quantity < quantity")
    total_invested = cursor.fetchone()[0] or 0

    cursor.execute("SELECT SUM((exit_price - entry_price) * exit_quantity) FROM trades WHERE exit_price IS NOT NULL AND exit_quantity IS NOT NULL")
    realized_pnl = cursor.fetchone()[0] or 0

    cursor.execute("""
        SELECT stock_name, SUM((exit_price - entry_price) * exit_quantity)
        FROM trades
        WHERE exit_price IS NOT NULL AND exit_quantity IS NOT NULL
        GROUP BY stock_name
    """)
    rows = cursor.fetchall()
    conn.close()

    stocks = [r[0] for r in rows]
    stock_pnls = [round(r[1], 2) for r in rows]
    stock_colors = ['green' if r[1] >= 0 else 'red' for r in rows]

    metrics = {
        'total_trades': total_trades,
        'open_trades': open_trades,
        'closed_trades': closed_trades,
        'total_invested': total_invested,
        'realized_pnl': realized_pnl,
        'stocks': stocks,
        'stock_pnls': stock_pnls,
        'stock_colors': stock_colors,
        'status_labels': ['Open', 'Closed'],
        'status_data': [open_trades, closed_trades]
    }

    return render_template('dashboard.html', dashboard_data=metrics)


# Calendar Page
@app.route('/calendar')
def calendar():
    return render_template('calendar.html')

# Resources Page
@app.route('/resources')
def resources():
    return render_template('resources.html')

# Placeholder: Edit Trade
@app.route('/edit/<int:trade_id>', methods=['GET', 'POST'])
def edit_trade(trade_id):
    conn = connect_db()
    cursor = conn.cursor()

    if request.method == 'POST':
        stock_name = request.form['stock_name']
        quantity = int(request.form['quantity'])
        entry_price = float(request.form['entry_price'])
        entry_date = request.form['entry_date']
        entry_note = request.form['entry_note']
        invested_amount = quantity * entry_price

        cursor.execute("""
            UPDATE trades
            SET stock_name=%s, quantity=%s, entry_price=%s, invested_amount=%s,
                entry_date=%s, entry_note=%s
            WHERE id=%s
        """, (stock_name, quantity, entry_price, invested_amount, entry_date, entry_note, trade_id))
        conn.commit()
        conn.close()
        return redirect('/trades')

    cursor.execute("SELECT * FROM trades WHERE id = %s", (trade_id,))
    trade = cursor.fetchone()
    conn.close()
    return render_template('edit_trade.html', trade=trade)


# Placeholder: Close Trade
@app.route('/close/<int:trade_id>', methods=['GET', 'POST'])
def close_trade(trade_id):
    conn = connect_db()
    cursor = conn.cursor()

    if request.method == 'POST':
        exit_price = float(request.form['exit_price'])
        exit_quantity = int(request.form['exit_quantity'])
        exit_date = request.form['exit_date']
        journal = request.form['journal']

        # Fetch entry quantity and date
        cursor.execute("SELECT quantity, entry_date FROM trades WHERE id = %s", (trade_id,))
        entry_quantity, entry_date = cursor.fetchone()

        # Convert entry_date to datetime
        entry_date = entry_date if isinstance(entry_date, datetime) else datetime.combine(entry_date, datetime.min.time())
        exit_date_obj = datetime.strptime(exit_date, "%Y-%m-%d")
        duration = (exit_date_obj - entry_date).days

        # Validation logic
        if exit_quantity > entry_quantity:
            conn.close()
            return f"<h3 style='color:red;'>Error: Exit quantity ({exit_quantity}) cannot exceed purchased quantity ({entry_quantity}). Please correct it.</h3>"

        elif exit_quantity < entry_quantity:
            # Partial exit: update exit fields but keep trade open
            cursor.execute("""
                UPDATE trades
                SET exit_price=%s, exit_quantity=%s, exit_date=%s,
                    trade_duration=%s, journal=%s
                WHERE id=%s
            """, (exit_price, exit_quantity, exit_date, duration, journal, trade_id))
            conn.commit()
            conn.close()
            return f"<h3 style='color:orange;'>Partial exit recorded. Trade remains open with {entry_quantity - exit_quantity} shares.</h3><a href='/trades'>Back to Trades</a>"

        else:
            # Full exit: close trade
            cursor.execute("""
                UPDATE trades
                SET exit_price=%s, exit_quantity=%s, exit_date=%s,
                    trade_duration=%s, journal=%s
                WHERE id=%s
            """, (exit_price, exit_quantity, exit_date, duration, journal, trade_id))
            conn.commit()
            conn.close()
            return redirect('/trades')

    # GET request: show close form
    cursor.execute("SELECT * FROM trades WHERE id = %s", (trade_id,))
    trade = cursor.fetchone()
    conn.close()
    return render_template('close_trade.html', trade=trade)

# Placeholder: Delete Trade
@app.route('/delete/<int:trade_id>')
def delete_trade(trade_id):
    try:
        conn = connect_db()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM trades WHERE id = %s", (trade_id,))
        conn.commit()
        conn.close()
        return redirect('/trades')
    except Exception as e:
        return f"<h3 style='color:red;'>Error deleting trade: {e}</h3><a href='/trades'>Back to Trades</a>"



# Optional: Test DB Connection
@app.route('/db_test')
def db_test():
    try:
        conn = connect_db()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM trades;")
        count = cursor.fetchone()[0]
        conn.close()
        return f"Trades table connected successfully. Total records: {count}"
    except Exception as e:
        return f"Database error: {e}"

if __name__ == '__main__':
    app.run(debug=True)
