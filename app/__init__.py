from flask import Flask, render_template, request, g
from config import Config
from flask_login import current_user, login_required
from dotenv import load_dotenv
from flask_wtf.csrf import CSRFProtect, generate_csrf  # ✅ Add this line
from app.extensions import db, login_manager, csrf, cache, mail  # ✅ Include mail
from app.models import Resource
from .logging_config import setup_logging   # ✅ import your logging setup
from prometheus_client import REGISTRY
from prometheus_flask_exporter import PrometheusMetrics, NO_PREFIX
import time
import pytz
from datetime import datetime

load_dotenv()

def create_app():
    flask_app = Flask(__name__)
    flask_app.config.from_object(Config)

    # Initialize extensions
    db.init_app(flask_app)
    login_manager.init_app(flask_app)
    login_manager.login_view = 'auth.login'
    csrf.init_app(flask_app)
    cache.init_app(flask_app)
    mail.init_app(flask_app)  # ✅ Initialize Flask-Mail
    # Import analytics models so the analytics DB tables are created
    import app.models_analytics  # noqa: F401

    # Register blueprints
    from app.routes.auth import auth_bp
    from app.routes.trades import trades_bp
    from app.routes.stats import stats_bp
    from app.routes.account import account_bp
    from app.routes.export import export_bp
    from app.routes.resources import resources_bp
    from app.routes.screeners_hub import screeners_hub_bp
    from app.routes.notes import notes_bp
    from app.routes.calendar import calendar_bp
    from app.routes.watchlist import watchlist_bp
    from app.routes.risk_calculator import risk_bp
    from app.routes.performers import performers_bp
    from app.routes.screener import screener_bp
    from app.routes.momentum_strategy import momentum_bp
    from app.routes.stage2_delivery import stage2_delivery_bp
    from app.routes.eps_screener import eps_bp
    # from routes.static_pages import static_pages
    from app.routes.vcp_screener import vcp_bp    
    from app.routes.period_performers import period_performers_bp
    from app.routes.volar_stage2_ind_screener import volar_bp
    from app.routes.earnings_screen import earnings_bp
    from app.routes.stage2_screener_us import screener_us_bp
    from app.routes.stage2_india import screener_india_bp
    from app.routes.hh_hl_india import hh_hl_bp
    from app.routes.ll_lh_india import ll_lh_bp
    from app.routes.volar_stage2_us_screener import volar_us_bp
    from app.routes.adaptive_volar_us_scr import volar_us_adaptive_bp
    from app.routes.adaptive_volar_ind_scr import volar_ind_adaptive_bp
    from app.routes.ai_analyst import ai_analyst_bp
    from app.routes.rs_roc_ind_screener import rs_roc_bp
    from app.routes.rs_roc_us_screener import rs_roc_us_bp
    from app.routes.chart import chart_bp
    from app.routes.gap_volume_us_screener import gap_vol_bp
    from app.routes.gap_volume_india_screener import gap_vol_india_bp
    from app.routes.trendline_screener import trendline_bp
    from app.routes.ibd_rating_engine_us import ibd_engine_us_bp
    from app.routes.ibd_rating_engine_ind import ibd_engine_ind_bp
    from app.routes.stage2_launchpad_screener import stage2_launchpad_bp
    from app.routes.stage2_launchpad_us import stage2_launchpad_us_bp
    from app.routes.stage2_launchpad_india import stage2_launchpad_india_bp
    from app.routes.chart_us import chart_us_bp
    from app.routes.chart_combined import chart_combined_bp
    from app.routes.adaptive_rs_4d_screener import adaptive_4d_bp
    from app.routes.chart_carousel import chart_carousel_bp
    from app.routes.chart_weinstein import chart_weinstein_bp
    from app.routes.chart_multiframe import chart_multiframe_bp
    from app.routes.ai_engine import ai_engine_bp
    from app.routes.hh_hl_us import hh_hl_us_bp
    from app.routes.ipo_screener import ipo_screener_bp
    from app.routes.minervini_ind_screener import minervini_bp
    from app.routes.delivery_surge_screener import delivery_surge_bp
    from app.routes.us_volume_surge_screener import us_vol_surge_bp
    from app.routes.quant_screeners import quant_screeners_bp
    from app.routes.momentum_scanner    import momentum_scan_bp
    from app.routes.momentum_scanner_us import momentum_scan_us_bp
    from app.routes.position_tracker  import position_tracker_bp
    from app.routes.trade_journal     import trade_journal_bp
    from app.routes.cache_admin import cache_admin_bp
    from app.routes.quant_screeners_us import quant_screeners_us_bp
    from app.routes.ma_screener import ma_screener_bp
    from app.routes.universal_screener import universal_bp
    from app.routes.scan_suite import scan_suite_bp, init_scheduler
    from app.routes.staircase_screener import staircase_bp
    from app.routes.trading_analytics import trading_analytics_bp
    from app.routes.chart_ind import chart_ind_bp
    from app.routes.techfund_screener_india import techfund_ind_bp
    from app.routes.techfund_screener_us    import techfund_us_bp
    from app.routes.chart_screener import chart2_bp
    from app.routes.pattern_screener import pattern_bp
    from app.routes.trade_playbook   import playbook_bp
    from app.routes.signal_convergence import convergence_bp
    from app.routes.minervini_us_screener import minervini_us_bp
    from app.routes.candle_screener import candle_bp
    from app.routes.pre_market import pre_market_bp
    from app.routes.qullamaggie_screener import qullamaggie_bp
    from app.routes.quarterly_analyzer import quarterly_bp
    from app.routes.elliott_wave_screener import elliott_bp
    from app.routes.elliott_wave_screener_us import elliott_us_bp
    from app.routes.rsi_breakout_screener import rsi_breakout_bp
    from app.routes.sigma_line_screener import sigma_bp
    from app.routes.rocket_stocks import rocket_stocks_bp
    from app.routes.minervini_guide import minervini_guide_bp

    flask_app.register_blueprint(rsi_breakout_bp)
    flask_app.register_blueprint(sigma_bp)
    flask_app.register_blueprint(rocket_stocks_bp)
    flask_app.register_blueprint(minervini_guide_bp)
    flask_app.register_blueprint(quarterly_bp)
    flask_app.register_blueprint(elliott_bp)
    flask_app.register_blueprint(elliott_us_bp)
    flask_app.register_blueprint(qullamaggie_bp)
    flask_app.register_blueprint(pre_market_bp)
    flask_app.register_blueprint(candle_bp)
    flask_app.register_blueprint(convergence_bp)
    flask_app.register_blueprint(minervini_us_bp)
    flask_app.register_blueprint(playbook_bp)
    flask_app.register_blueprint(pattern_bp)
    flask_app.register_blueprint(chart2_bp)
    flask_app.register_blueprint(chart_ind_bp)
    flask_app.register_blueprint(trading_analytics_bp)
    flask_app.register_blueprint(staircase_bp)
    flask_app.register_blueprint(scan_suite_bp)
    init_scheduler(flask_app)
    flask_app.register_blueprint(universal_bp)
    flask_app.register_blueprint(ma_screener_bp)
    flask_app.register_blueprint(quant_screeners_us_bp)
    flask_app.register_blueprint(cache_admin_bp)
    flask_app.register_blueprint(momentum_scan_bp)
    flask_app.register_blueprint(momentum_scan_us_bp)
    flask_app.register_blueprint(position_tracker_bp)
    flask_app.register_blueprint(trade_journal_bp)
    flask_app.register_blueprint(quant_screeners_bp)
    flask_app.register_blueprint(us_vol_surge_bp, url_prefix="/us-vol")
    flask_app.register_blueprint(minervini_bp)
    flask_app.register_blueprint(ipo_screener_bp)
    flask_app.register_blueprint(hh_hl_us_bp)
    flask_app.register_blueprint(ai_engine_bp)
    flask_app.register_blueprint(chart_multiframe_bp)
    flask_app.register_blueprint(chart_weinstein_bp)
    flask_app.register_blueprint(chart_carousel_bp)
    flask_app.register_blueprint(adaptive_4d_bp)
    flask_app.register_blueprint(chart_combined_bp)
    flask_app.register_blueprint(chart_us_bp)
    flask_app.register_blueprint(ibd_engine_ind_bp)
    flask_app.register_blueprint(rs_roc_us_bp)
    flask_app.register_blueprint(rs_roc_bp)
    flask_app.register_blueprint(earnings_bp)
    flask_app.register_blueprint(period_performers_bp)
    flask_app.register_blueprint(vcp_bp, url_prefix="/vcp")
    flask_app.register_blueprint(eps_bp, url_prefix="/eps")
    flask_app.register_blueprint(stage2_delivery_bp)
    flask_app.register_blueprint(momentum_bp)
    flask_app.register_blueprint(delivery_surge_bp)
    flask_app.register_blueprint(screener_bp, url_prefix="/screener")
    flask_app.register_blueprint(risk_bp, url_prefix='/tools')
    flask_app.register_blueprint(calendar_bp)
    flask_app.register_blueprint(screeners_hub_bp)
    flask_app.register_blueprint(auth_bp)
    flask_app.register_blueprint(trades_bp)
    flask_app.register_blueprint(stats_bp, url_prefix='/stats')
    flask_app.register_blueprint(account_bp, url_prefix='/account')
    flask_app.register_blueprint(export_bp)
    flask_app.register_blueprint(resources_bp, url_prefix='/resources')    
    flask_app.register_blueprint(notes_bp)
    flask_app.register_blueprint(watchlist_bp)
    flask_app.register_blueprint(performers_bp, url_prefix="/performers")
    # delivery_bp removed — /delivery/delivery-surge page retired
    # flask_app.register_blueprint(static_pages)
    flask_app.register_blueprint(volar_bp)    
    flask_app.register_blueprint(screener_us_bp)
    flask_app.register_blueprint(screener_india_bp)
    flask_app.register_blueprint(hh_hl_bp)
    flask_app.register_blueprint(ll_lh_bp)
    flask_app.register_blueprint(volar_us_bp)
    flask_app.register_blueprint(volar_us_adaptive_bp)
    flask_app.register_blueprint(volar_ind_adaptive_bp)
    flask_app.register_blueprint(ai_analyst_bp)
    flask_app.register_blueprint(chart_bp)
    flask_app.register_blueprint(gap_vol_bp)
    flask_app.register_blueprint(gap_vol_india_bp)
    flask_app.register_blueprint(trendline_bp)
    flask_app.register_blueprint(ibd_engine_us_bp)
    flask_app.register_blueprint(stage2_launchpad_bp)
    flask_app.register_blueprint(stage2_launchpad_us_bp)
    flask_app.register_blueprint(stage2_launchpad_india_bp)
    flask_app.register_blueprint(techfund_ind_bp)
    flask_app.register_blueprint(techfund_us_bp)
    


    # Home route
    @flask_app.route('/')
    @login_required
    def home():
        return render_template('home.html')

    # Inject pinned resources for navbar or sidebar
    @flask_app.context_processor
    def inject_pinned_resources():
        if login_manager._login_disabled or not hasattr(flask_app, 'login_manager'):
            return dict(pinned_resources=[])
        if current_user.is_authenticated:
            pinned = Resource.query.filter_by(user_id=current_user.id, pinned=True).order_by(Resource.title).all()
            return dict(pinned_resources=pinned)
        return dict(pinned_resources=[])

    # ✅ Inject CSRF token globally for manual forms
    @flask_app.context_processor
    def inject_csrf_token():
        return dict(csrf_token=generate_csrf())

    import os as _os
    from app.services.login_patterns import login_charts as _login_charts
    flask_app.jinja_env.globals['login_pattern_charts'] = _login_charts
    from app.error_handlers import register_error_handlers
    register_error_handlers(flask_app)
    flask_app.jinja_env.filters['basename'] = lambda p: _os.path.basename(p) if p else ''
    from app import sector_style as _sec
    flask_app.jinja_env.globals.update(sector_badge=_sec.sector_badge, sector_theme=_sec.sector_theme, sector_css=_sec.sector_css, sector_map_json=_sec.sector_map_json)

        # ✅ Enable logging
    setup_logging(flask_app)
    metrics = PrometheusMetrics(
    flask_app,
    path='/metrics',
    default=True,
    default_labels={'app': 'trading_screener'},
    group_by='endpoint',
    )

    # ✅ Request timing with IST timestamps
    IST = pytz.timezone('Asia/Kolkata')

    @flask_app.before_request
    def _before():
        g.t0 = time.perf_counter()

    @flask_app.after_request
    def _after(response):
        try:
            ms      = round((time.perf_counter() - g.t0) * 1000, 2)
            ist     = datetime.now(IST).strftime('%d-%b-%Y %H:%M:%S IST')
            status  = response.status_code
            method  = request.method
            path    = request.path
            # Skip noisy endpoints from logs (keep metrics clean)
            if path not in ('/metrics', '/static', '/favicon.ico'):
                level = flask_app.logger.warning if status >= 400 else flask_app.logger.info
                level(f"{ist} | {method} {path} | {status} | {ms}ms")
        except Exception:
            pass
        return response

    # ── Migrate trades table: add market column if missing ────────────────────
    with flask_app.app_context():
        try:
            import sqlite3 as _sqlite3
            _db_path = flask_app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
            with _sqlite3.connect(_db_path) as _c:
                _existing = {r[1] for r in _c.execute("PRAGMA table_info(trades)")}
                if "market" not in _existing:
                    _c.execute("ALTER TABLE trades ADD COLUMN market TEXT DEFAULT 'India'")
        except Exception:
            pass

    # ── Create strategies table if missing ────────────────────────────────────
    with flask_app.app_context():
        try:
            import sqlite3 as _sqlite3
            _db_path = flask_app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
            with _sqlite3.connect(_db_path) as _c:
                _c.execute("""
                    CREATE TABLE IF NOT EXISTS strategies (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(name, user_id)
                    )
                """)
        except Exception:
            pass

    # ── Create account-performance tables if missing ──────────────────────────
    with flask_app.app_context():
        try:
            from app.models import Account, CashFlow, FeeTrueUp
            Account.__table__.create(db.engine, checkfirst=True)
            CashFlow.__table__.create(db.engine, checkfirst=True)
            FeeTrueUp.__table__.create(db.engine, checkfirst=True)
        except Exception:
            pass

    return flask_app
#app = create_app()