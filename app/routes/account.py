from datetime import date
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from flask_wtf.csrf import validate_csrf, CSRFError

from app.extensions import db
from app.models import Account, CashFlow, FeeTrueUp, Trade
from app.account_perf import FEE_PRESETS, build_account_performance

account_bp = Blueprint('account', __name__, template_folder='../templates')


def _market():
    m = request.values.get('market', 'India')
    return m if m in ('India', 'US') else 'India'


def _float(name, default=0.0):
    raw = (request.form.get(name) or '').strip().replace(',', '')
    return float(raw) if raw else default


@account_bp.route('/', methods=['GET', 'POST'])
@login_required
def account_settings():
    market = _market()
    account = Account.query.filter_by(user_id=current_user.id, market=market).first()

    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'))
            action = request.form.get('action')

            if action == 'save_account':
                capital = _float('starting_capital')
                start = date.fromisoformat(request.form['start_date'])
                if capital <= 0:
                    raise ValueError("Starting capital must be greater than 0.")
                if account is None:
                    account = Account(user_id=current_user.id, market=market)
                    db.session.add(account)
                account.starting_capital = capital
                account.start_date = start
                account.fees_enabled = request.form.get('fees_enabled') == 'on'
                account.fee_preset = request.form.get('fee_preset') or None
                account.buy_fee_pct = _float('buy_fee_pct')
                account.sell_fee_pct = _float('sell_fee_pct')
                account.buy_flat_fee = _float('buy_flat_fee')
                account.sell_flat_fee = _float('sell_flat_fee')
                db.session.commit()
                flash(f"{market} account saved.", "success")

            elif action == 'add_flow':
                if account is None:
                    raise ValueError("Set up the account first.")
                kind = request.form.get('kind', 'deposit')
                amount = abs(_float('amount'))
                d = date.fromisoformat(request.form['date'])
                if amount <= 0:
                    raise ValueError("Amount must be greater than 0.")
                if d < account.start_date:
                    raise ValueError("Date is before the account start date.")
                db.session.add(CashFlow(
                    user_id=current_user.id, market=market, date=d,
                    amount=amount if kind == 'deposit' else -amount,
                    note=(request.form.get('note') or '').strip()[:200]))
                db.session.commit()
                flash("Cash flow added.", "success")

            elif action == 'add_trueup':
                if account is None:
                    raise ValueError("Set up the account first.")
                ps = date.fromisoformat(request.form['period_start'])
                pe = date.fromisoformat(request.form['period_end'])
                actual = _float('actual_fees')
                if pe < ps:
                    raise ValueError("Period end is before period start.")
                if ps < account.start_date:
                    raise ValueError("Period starts before the account start date.")
                if pe > date.today():
                    raise ValueError("Period end is in the future.")
                if actual < 0:
                    raise ValueError("Actual charges cannot be negative.")
                clash = FeeTrueUp.query.filter_by(user_id=current_user.id, market=market).filter(
                    FeeTrueUp.period_start <= pe, FeeTrueUp.period_end >= ps).first()
                if clash:
                    raise ValueError(f"Overlaps an existing true-up ({clash.period_start:%d-%b-%Y} to {clash.period_end:%d-%b-%Y}).")
                db.session.add(FeeTrueUp(user_id=current_user.id, market=market, period_start=ps,
                                         period_end=pe, actual_fees=actual,
                                         note=(request.form.get('note') or '').strip()[:200]))
                db.session.commit()
                flash("Fee true-up saved.", "success")

            elif action == 'delete_trueup':
                tu = FeeTrueUp.query.filter_by(
                    id=int(request.form['trueup_id']), user_id=current_user.id).first_or_404()
                db.session.delete(tu)
                db.session.commit()
                flash("Fee true-up deleted.", "success")

            elif action == 'delete_flow':
                cf = CashFlow.query.filter_by(
                    id=int(request.form['flow_id']), user_id=current_user.id).first_or_404()
                db.session.delete(cf)
                db.session.commit()
                flash("Cash flow deleted.", "success")

        except CSRFError:
            flash("Invalid or missing CSRF token.", "error")
        except Exception as e:
            db.session.rollback()
            flash(str(e), "error")
        return redirect(url_for('account.account_settings', market=market))

    flows = CashFlow.query.filter_by(user_id=current_user.id, market=market) \
        .order_by(CashFlow.date.desc(), CashFlow.id.desc()).all()
    trades = [t for t in Trade.query.filter_by(user_id=current_user.id).all()
              if (t.market or 'India') == market]
    trueups = FeeTrueUp.query.filter_by(user_id=current_user.id, market=market).all()
    perf = build_account_performance(account, flows, trades, trueups=trueups)
    return render_template('account.html', market=market, account=account, flows=flows,
                           perf=perf, presets=FEE_PRESETS,
                           currency='$' if market == 'US' else '₹',
                           today=date.today())
