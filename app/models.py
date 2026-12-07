from app.extensions import db
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, date, timezone
from itsdangerous import URLSafeTimedSerializer
from flask import current_app
from sqlalchemy import event


class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(128), nullable=False)

    trades = db.relationship('Trade', backref='user', lazy=True)
    strategies = db.relationship('Strategy', backref='user', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method='pbkdf2:sha256')

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
    def get_reset_token(self, expires_sec=1800):
        """Generate a secure token for password reset."""
        s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
        return s.dumps(self.id)

    @staticmethod
    def verify_reset_token(token):
        """Verify the token and return the user if valid."""
        s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
        try:
            user_id = s.loads(token, max_age=1800)
        except Exception:
            return None
        return User.query.get(user_id)


class Trade(db.Model):
    __tablename__ = 'trades'

    id = db.Column(db.Integer, primary_key=True)
    stock_name = db.Column(db.String(20), nullable=False)
    entry_note = db.Column(db.Text)  # Optional note at entry
    journal = db.Column(db.Text)     # Optional summary or combined notes
    entry_date = db.Column(db.Date)  # First buy date
    exit_date = db.Column(db.Date)   # Final sell date
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(10), nullable=False, default="Open")
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    strategy_tag = db.Column(db.String(50), nullable=True)
    # Risk management fields (synced from Trade Playbook)
    stop_loss      = db.Column(db.Float, nullable=True)
    target_1       = db.Column(db.Float, nullable=True)
    target_2       = db.Column(db.Float, nullable=True)
    signal_sources = db.Column(db.Text,  nullable=True)   # JSON list of screener names
    playbook_id    = db.Column(db.Integer, nullable=True) # ref to playbook trades.id
    market         = db.Column(db.String(10), nullable=True, default="India")  # 'India' or 'US'
    entries = db.relationship('TradeEntry', backref='trade', lazy=True)
    exits = db.relationship('TradeExit', backref='trade', lazy=True)
    @property
    def pnl(self):
        if self.status.lower() != 'closed':
            return 0

        total_entry = sum(e.price * e.quantity for e in self.entries if e.price and e.quantity)
        total_exit = sum(x.price * x.quantity for x in self.exits if x.price and x.quantity)

        return round(total_exit - total_entry, 2)
    @property
    def realized_profit(self):
        if not self.exits or not self.entries:
            return 0

        total_entry = sum(e.price * e.quantity for e in self.entries if e.price and e.quantity)
        total_quantity = sum(e.quantity for e in self.entries if e.quantity)

        if total_quantity == 0:
            return 0

        avg_entry_price = total_entry / total_quantity

        profit = sum((x.price - avg_entry_price) * x.quantity for x in self.exits if x.price and x.quantity)
        return round(profit, 2)


class TradeEntry(db.Model):
    __tablename__ = 'trade_entries'
    id = db.Column(db.Integer, primary_key=True)
    quantity = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Float, nullable=False)
    date = db.Column(db.Date, nullable=False)
    trade_id = db.Column(db.Integer, db.ForeignKey('trades.id'), nullable=False)
    invested_amount = db.Column(db.Numeric, nullable=True)
    note = db.Column(db.Text)

class TradeExit(db.Model):
    __tablename__ = 'trade_exits'
    id = db.Column(db.Integer, primary_key=True)
    quantity = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Float, nullable=False)
    date = db.Column(db.Date, nullable=False)
    trade_id = db.Column(db.Integer, db.ForeignKey('trades.id'), nullable=False)
    exit_amount = db.Column(db.Numeric, nullable=True)
    note = db.Column(db.Text)


@event.listens_for(TradeEntry, 'before_insert')
@event.listens_for(TradeEntry, 'before_update')
def _compute_invested(mapper, connection, target):
    if target.price is not None and target.quantity is not None:
        target.invested_amount = round(float(target.price) * float(target.quantity), 2)


@event.listens_for(TradeExit, 'before_insert')
@event.listens_for(TradeExit, 'before_update')
def _compute_exit(mapper, connection, target):
    if target.price is not None and target.quantity is not None:
        target.exit_amount = round(float(target.price) * float(target.quantity), 2)

class Resource(db.Model):
    __tablename__ = 'resources'  # ✅ Match your actual table name

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    url = db.Column(db.String(255), nullable=False)
    note = db.Column(db.Text)
    category = db.Column(db.String(50))
    tags = db.Column(db.String(100))
    pinned = db.Column(db.Boolean, default=False)
    last_accessed = db.Column(db.DateTime)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'))  # ✅ match your users table

class DayNote(db.Model):
    __tablename__ = 'day_notes'
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    summary = db.Column(db.String(255), nullable=False)
    content = db.Column(db.Text, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    note_type = db.Column(db.String(50), nullable=True, default='General')
    tag = db.Column(db.String(200), nullable=True)
    updated_at = db.Column(db.DateTime, nullable=True)
    images = db.relationship('NoteImage', backref='note', cascade='all, delete-orphan')

class NoteImage(db.Model):
    __tablename__ = 'note_images'
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    original_filename = db.Column(db.String(255), nullable=True)
    note_id = db.Column(db.Integer, db.ForeignKey('day_notes.id'))


class Watchlist(db.Model):
    __tablename__ = 'watchlist'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    stock_name = db.Column(db.String(50), nullable=False)
    market = db.Column(db.String(10), nullable=False, default='India')   # 'India' or 'US'
    added_price = db.Column(db.Numeric(10, 2), nullable=True)
    # kept nullable for backward-compat with old rows
    target_price = db.Column(db.Numeric(10, 2), nullable=True)
    stop_loss = db.Column(db.Numeric(10, 2), nullable=True)
    expected_move = db.Column(db.Numeric(10, 2), nullable=True)
    setup_type = db.Column(db.String(30), nullable=True)
    confidence = db.Column(db.String(10))
    date_added = db.Column(db.Date, nullable=False, default=date.today)
    notes = db.Column(db.Text)
    status = db.Column(db.String(20), nullable=False, default='Open')
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    user = db.relationship('User', backref='watchlist_items')

# Stage2Stock models.py
class Stage2Stock(db.Model):
    __tablename__ = 'stage2_stocks'
    id = db.Column(db.Integer, primary_key=True)
    symbol = db.Column(db.String(20), nullable=False)
    price = db.Column(db.Float)
    ma_30w = db.Column(db.Float)
    volume = db.Column(db.BigInteger)
    vol_avg = db.Column(db.BigInteger)
    rs = db.Column(db.Float)
    date = db.Column(db.DateTime, nullable=False)

# models Momentum

class MomentumPortfolio(db.Model):
    __tablename__ = 'momentum_portfolio'
    id = db.Column(db.Integer, primary_key=True)
    symbol = db.Column(db.String(20), nullable=False)
    buy_price = db.Column(db.Numeric(10, 2), nullable=False)
    buy_date = db.Column(db.Date, nullable=False)
    source_rank = db.Column(db.Integer, nullable=False)
    holding_status = db.Column(db.String(10), default='active')  # 'active' or 'removed'
# models Momentum Trades
class MomentumTrade(db.Model):
    __tablename__ = 'momentum_trades'
    id = db.Column(db.Integer, primary_key=True)
    symbol = db.Column(db.String(20), nullable=False)
    action = db.Column(db.String(4), nullable=False)  # BUY or SELL
    price = db.Column(db.Numeric(10, 2), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    trade_date = db.Column(db.Date, nullable=False)
    profit_loss_pct = db.Column(db.Numeric(6, 2))   # % return (only for SELL)
    profit_loss_value = db.Column(db.Numeric(12, 2))  # ₹ gain/loss (only for SELL)
    notes = db.Column(db.Text)
    portfolio_id = db.Column(db.Integer, db.ForeignKey("momentum_portfolio.id"))
    portfolio = db.relationship("MomentumPortfolio", backref="trades")


# models Delivery Surge Stock
class DeliverySurgeStock(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    symbol = db.Column(db.String(20), nullable=False)
    date = db.Column(db.Date, nullable=False)
    price = db.Column(db.Float)
    volume = db.Column(db.BigInteger)
    delivery_spike = db.Column(db.Float)
    roc_21d = db.Column(db.Float)
    rs_vs_index_21d = db.Column(db.Float)

    def __repr__(self):
        return f"<DeliverySurgeStock {self.symbol} @ {self.date}>"

#Stage2DeliveryStock modal
class Stage2DeliveryStock(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    symbol = db.Column(db.String(20), nullable=False)
    date = db.Column(db.Date, nullable=False)
    price = db.Column(db.Float)
    volume = db.Column(db.BigInteger)
    delivery_spike = db.Column(db.Float)
    roc_21d = db.Column(db.Float)
    rs_vs_index_21d = db.Column(db.Float)

    def __repr__(self):
        return f"<Stage2DeliveryStock {self.symbol} @ {self.date}>"

class EPSScreenerResult(db.Model):
    __tablename__ = 'eps_screener_results'

    id = db.Column(db.Integer, primary_key=True)
    symbol = db.Column(db.String(20), nullable=False)
    symbol_clean = db.Column(db.String(20), nullable=False)
    screener_date = db.Column(db.Date, nullable=False)
    price = db.Column(db.Numeric(10, 2))
    volume = db.Column(db.BigInteger)
    delivery = db.Column(db.Numeric(20, 2))
    eps_growth_q1 = db.Column(db.Numeric(12, 2))
    eps_growth_q2 = db.Column(db.Numeric(12, 2))
    eps_growth_q3 = db.Column(db.Numeric(12, 2))
    roc_21d = db.Column(db.Numeric(6, 2))
    rs_vs_index_21d = db.Column(db.Numeric(6, 2))
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    def __repr__(self):
        return f"<EPSScreenerResult {self.symbol_clean} @ {self.screener_date}>"


class Strategy(db.Model):
    __tablename__ = 'strategies'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (db.UniqueConstraint('name', 'user_id', name='uq_strategy_name_user'),)

    def __repr__(self):
        return f"<Strategy {self.name}>"

class Account(db.Model):
    """One trading account per user per market (India / US): starting capital + fee profile."""
    __tablename__ = 'accounts'
    __table_args__ = (db.UniqueConstraint('user_id', 'market', name='uq_account_user_market'),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    market = db.Column(db.String(10), nullable=False)          # 'India' or 'US'
    starting_capital = db.Column(db.Float, nullable=False, default=0.0)
    start_date = db.Column(db.Date, nullable=False)
    # Automatic fee estimate (no per-trade typing): % of turnover + flat per order
    fees_enabled = db.Column(db.Boolean, nullable=False, default=False)
    fee_preset = db.Column(db.String(40), nullable=True)
    buy_fee_pct = db.Column(db.Float, nullable=False, default=0.0)    # % of buy value
    sell_fee_pct = db.Column(db.Float, nullable=False, default=0.0)   # % of sell value
    buy_flat_fee = db.Column(db.Float, nullable=False, default=0.0)   # per buy order
    sell_flat_fee = db.Column(db.Float, nullable=False, default=0.0)  # per sell order


class CashFlow(db.Model):
    """Deposit (+) or withdrawal (-) on a market's account."""
    __tablename__ = 'cash_flows'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    market = db.Column(db.String(10), nullable=False)
    date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False)               # + deposit, - withdrawal
    note = db.Column(db.String(200))


class FeeTrueUp(db.Model):
    """Actual total charges for a period (from the broker's statement). The app replaces its
    own estimate for that period with this figure, booked on the period's last day."""
    __tablename__ = 'fee_true_ups'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    market = db.Column(db.String(10), nullable=False)
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    actual_fees = db.Column(db.Float, nullable=False)
    note = db.Column(db.String(200))


# ── Stats cache invalidation ──────────────────────────────────────────────────
# Any change to a trade, buy entry or sell exit bumps a global version that is part
# of the stats cache key, so the Stats page never shows stale numbers after an edit.
def _mark_stats_dirty(mapper, connection, target):
    from sqlalchemy.orm import object_session
    sess = object_session(target)
    if sess is not None:
        sess.info['stats_dirty'] = True


for _model in (Trade, TradeEntry, TradeExit, Account, CashFlow, FeeTrueUp):
    for _evt in ('after_insert', 'after_update', 'after_delete'):
        event.listen(_model, _evt, _mark_stats_dirty)


@event.listens_for(db.session, 'after_commit')
def _bump_stats_version(session):
    if session.info.pop('stats_dirty', False):
        import time
        from app.extensions import cache
        try:
            cache.set('stats_ver', time.time_ns(), timeout=0)
        except Exception:
            pass


@event.listens_for(db.session, 'after_rollback')
def _clear_stats_dirty(session):
    session.info.pop('stats_dirty', None)
