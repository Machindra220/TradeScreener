from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.extensions import db
from app.models import Watchlist
from datetime import date
from flask_wtf.csrf import validate_csrf, CSRFError

watchlist_bp = Blueprint('watchlist', __name__, url_prefix='/watchlist')


def _fetch_live_prices(symbols_by_market):
    """Fetch latest close price for a list of symbols split by market.
    Returns {symbol: price} dict. Silent on failures.
    """
    from app.services.market_data_cache import get_price_history_bulk, us_cache

    prices = {}

    def _latest(df, sym):
        try:
            if df is None or df.empty:
                return None
            col = next((c for c in ('Close', 'close') if c in df.columns), None)
            return float(df[col].dropna().iloc[-1]) if col else None
        except Exception:
            return None

    india_syms = symbols_by_market.get('India', [])
    us_syms = symbols_by_market.get('US', [])

    if india_syms:
        yf_syms = [s if s.endswith('.NS') or s.endswith('.BO') else s + '.NS' for s in india_syms]
        try:
            res, _ = get_price_history_bulk(yf_syms, interval='1d', lookback_days=5,
                                            progress_callback=lambda *a: None)
            for raw, yf in zip(india_syms, yf_syms):
                prices[raw] = _latest(res.get(yf), yf)
        except Exception:
            pass

    if us_syms:
        try:
            res, _ = us_cache.get_price_history_bulk(us_syms, interval='1d', lookback_days=5)
            for sym in us_syms:
                prices[sym] = _latest(res.get(sym), sym)
        except Exception:
            pass

    return prices


@watchlist_bp.route('/', methods=['GET', 'POST'])
@login_required
def add():
    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'))
            stock_name = request.form.get('stock_name', '').strip().upper()
            market = request.form.get('market', 'India').strip()
            added_price_raw = request.form.get('added_price', '').strip()
            added_price = float(added_price_raw) if added_price_raw else None
            notes = request.form.get('notes', '').strip()
            date_added_raw = request.form.get('date_added', '').strip()
            date_added = date.fromisoformat(date_added_raw) if date_added_raw else date.today()

            if not stock_name:
                flash("Stock symbol is required.", "danger")
                return redirect(url_for('watchlist.add'))

            if market not in ('India', 'US'):
                market = 'India'

            item = Watchlist(
                user_id=current_user.id,
                stock_name=stock_name,
                market=market,
                added_price=added_price,
                date_added=date_added,
                notes=notes,
                status='Open',
            )
            db.session.add(item)
            db.session.commit()
            flash(f"{stock_name} added to Manual Watchlist.", "success")
            return redirect(url_for('watchlist.add'))

        except CSRFError:
            flash("Invalid or missing CSRF token.", "danger")
        except Exception as e:
            db.session.rollback()
            flash(f"Error adding to watchlist: {str(e)}", "danger")

    # --- GET ---
    market_filter = request.args.get('market', 'all').strip().lower()

    query = Watchlist.query.filter_by(user_id=current_user.id).order_by(Watchlist.date_added.desc())
    if market_filter == 'india':
        query = query.filter_by(market='India')
    elif market_filter == 'us':
        query = query.filter_by(market='US')

    rows = query.all()

    # Build live prices
    syms_by_market = {'India': [], 'US': []}
    for r in rows:
        syms_by_market.setdefault(r.market, []).append(r.stock_name)

    live = _fetch_live_prices(syms_by_market)

    enriched = []
    for r in rows:
        cp = live.get(r.stock_name)
        ap = float(r.added_price) if r.added_price else None
        change = None
        if cp and ap and ap > 0:
            change = round((cp - ap) / ap * 100, 2)
        enriched.append({
            'id': r.id,
            'stock_name': r.stock_name,
            'market': r.market,
            'added_price': ap,
            'current_price': cp,
            'change_pct': change,
            'date_added': r.date_added,
            'notes': r.notes,
            'status': r.status,
        })

    # Summary stats
    total = len(enriched)
    winners = sum(1 for e in enriched if e['change_pct'] is not None and e['change_pct'] > 0)
    losers  = sum(1 for e in enriched if e['change_pct'] is not None and e['change_pct'] < 0)

    return render_template(
        'watchlist.html',
        watchlist=enriched,
        market_filter=market_filter,
        total=total,
        winners=winners,
        losers=losers,
    )


@watchlist_bp.route('/edit/<int:item_id>', methods=['GET', 'POST'])
@login_required
def edit(item_id):
    item = Watchlist.query.filter_by(id=item_id, user_id=current_user.id).first_or_404()

    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'))
            item.stock_name = request.form.get('stock_name', '').strip().upper()
            item.market = request.form.get('market', 'India').strip()
            added_price_raw = request.form.get('added_price', '').strip()
            item.added_price = float(added_price_raw) if added_price_raw else None
            item.notes = request.form.get('notes', '').strip()
            date_added_raw = request.form.get('date_added', '').strip()
            item.date_added = date.fromisoformat(date_added_raw) if date_added_raw else item.date_added
            item.status = request.form.get('status', 'Open')

            if not item.stock_name:
                flash("Stock symbol is required.", "danger")
                return redirect(url_for('watchlist.edit', item_id=item.id))

            db.session.commit()
            flash(f"{item.stock_name} updated successfully.", "success")
            return redirect(url_for('watchlist.add'))

        except CSRFError:
            flash("Invalid or missing CSRF token.", "danger")
        except Exception as e:
            db.session.rollback()
            flash(f"Error updating watchlist: {str(e)}", "danger")

    return render_template('edit_watchlist.html', item=item)


@watchlist_bp.route('/delete/<int:item_id>', methods=['POST'])
@login_required
def delete(item_id):
    item = Watchlist.query.filter_by(id=item_id, user_id=current_user.id).first_or_404()
    try:
        validate_csrf(request.form.get('csrf_token'))
        db.session.delete(item)
        db.session.commit()
        flash(f"{item.stock_name} removed from watchlist.", "success")
    except CSRFError:
        flash("Invalid or missing CSRF token.", "danger")
    except Exception as e:
        db.session.rollback()
        flash(f"Error deleting watchlist item: {str(e)}", "danger")
    return redirect(url_for('watchlist.add'))
