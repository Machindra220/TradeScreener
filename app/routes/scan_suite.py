"""
scan_suite.py — Daily Scan Suite

Provides three automation modes:

MODE 1: One-click sequential runner (browser-driven)
  - User clicks "Run All" on the suite page
  - JavaScript POSTs each job in order, polls until done, waits 30s, starts next
  - Existing screener background threads do all the actual work
  - Zero changes to any existing screener

MODE 2: APScheduler auto-run (server-driven)
  - Runs the same sequence automatically at a configured time (e.g. 16:30 weekdays)
  - Only active if Flask process is running at the scheduled time
  - Enabled/disabled and configured from the suite page UI

MODE 3: Windows Task Scheduler / cron
  - External script (scan_runner.py in project root) calls Flask routes via HTTP
  - Works regardless of what the browser is doing
  - Instructions provided on the suite page
"""

import os
import sys
import json
import time
import threading
import logging
from datetime import datetime, time as dtime
from flask import Blueprint, render_template, request, jsonify

# APScheduler (optional — graceful fallback if not installed)
try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    _HAS_SCHEDULER = True
except ImportError:
    _HAS_SCHEDULER = False

scan_suite_bp = Blueprint("scan_suite", __name__)
log = logging.getLogger(__name__)

# ── Paths ─────────────────────────────────────────────────────────────────────
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_SUITE_DIR    = os.path.join(_PROJECT_ROOT, 'uploads', 'scan_suite')
_CONFIG_PATH  = os.path.join(_SUITE_DIR, 'suite_config.json')
_LOG_PATH     = os.path.join(_SUITE_DIR, 'suite_run_log.json')
os.makedirs(_SUITE_DIR, exist_ok=True)

# ── Default suite config ──────────────────────────────────────────────────────
# Each job: {id, label, post_url, progress_url, form, enabled}
# 'form' is the extra POST body fields (besides csrf_token which is added at runtime)
DEFAULT_JOBS = [
    {
        "id":           "stage2_us",
        "label":        "Stage 2 US",
        "market":       "US",
        "post_url":     "/stage2-us",
        "progress_url": "/stage2-us/progress",
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "stage2_ind",
        "label":        "Stage 2 India",
        "market":       "IND",
        "post_url":     "/stage2-india",
        "progress_url": "/stage2-india/progress",
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "vcp_us",
        "label":        "VCP US",
        "market":       "US",
        "post_url":     "/vcp/process-us",
        "page_url":     "/vcp/us",
        "progress_url": "/vcp/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "vcp_ind",
        "label":        "VCP India",
        "market":       "IND",
        "post_url":     "/vcp/process-ind",
        "page_url":     "/vcp/india",
        "progress_url": "/vcp/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "trendline_us",
        "label":        "Trendline US",
        "market":       "US",
        "post_url":     "/trendline-scan-us/process",
        "page_url":     "/trendline-scan-us",
        "progress_url": "/trendline-scan/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "trendline_ind",
        "label":        "Trendline India",
        "market":       "IND",
        "post_url":     "/trendline-scan-india/process",
        "page_url":     "/trendline-scan-india",
        "progress_url": "/trendline-scan/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "universal_us",
        "label":        "Universal US",
        "market":       "US",
        "post_url":     "/universal-screener",
        "progress_url": "/universal-screener/progress",
        "form":         {"market": "US"},
        "enabled":      True,
    },
    {
        "id":           "universal_ind",
        "label":        "Universal India",
        "market":       "IND",
        "post_url":     "/universal-screener",
        "progress_url": "/universal-screener/progress",
        "form":         {"market": "IND"},
        "enabled":      True,
    },
    {
        "id":           "ma_us",
        "label":        "MA Screener US",
        "market":       "US",
        "post_url":     "/ma-screener-us/process",
        "page_url":     "/ma-screener-us",
        "progress_url": "/ma-screener/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {"rules_json": "[]",
                         "scan_name": "Daily MA Suite",
                         "preset_key": "bullish_ema_alignment"},
        "enabled":      False,   # off by default — user picks a preset
    },
    {
        "id":           "ma_ind",
        "label":        "MA Screener India",
        "market":       "IND",
        "post_url":     "/ma-screener-india/process",
        "page_url":     "/ma-screener-india",
        "progress_url": "/ma-screener/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {"rules_json": "[]",
                         "scan_name": "Daily MA Suite",
                         "preset_key": "bullish_ema_alignment"},
        "enabled":      False,
    },
    {
        "id":           "hh_hl_us",
        "label":        "HH-HL US",
        "market":       "US",
        "post_url":     "/hh-hl-us",
        "progress_url": "/hh-hl-us/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "hh_hl_ind",
        "label":        "HH-HL India",
        "market":       "IND",
        "post_url":     "/hh-hl-india",
        "progress_url": "/hh-hl-india/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "avolar_us",
        "label":        "Adaptive VOLAR US",
        "market":       "US",
        "post_url":     "/volar-us-adaptive",
        "progress_url": "/volar-us-adaptive/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "avolar_ind",
        "label":        "Adaptive VOLAR India",
        "market":       "IND",
        "post_url":     "/volar-ind-adaptive",
        "progress_url": "/volar-ind-adaptive/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "gap_us",
        "label":        "Gap Volume US",
        "market":       "US",
        "post_url":     "/gap-volume-scan",
        "progress_url": None,
        "running_key":  None,
        "async_scan":   False,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "gap_ind",
        "label":        "Gap Volume India",
        "market":       "IND",
        "post_url":     "/gap-volume-india-scan",
        "progress_url": None,
        "running_key":  None,
        "async_scan":   False,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "rs_roc_us",
        "label":        "RS-ROC US",
        "market":       "US",
        "post_url":     "/rs-roc-us-momentum",
        "progress_url": None,
        "running_key":  None,
        "async_scan":   False,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "rs_roc_ind",
        "label":        "RS-ROC India",
        "market":       "IND",
        "post_url":     "/rs-roc-momentum",
        "progress_url": None,
        "running_key":  None,
        "async_scan":   False,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "volar_stage2_us",
        "label":        "VOLAR Stage 2 US",
        "market":       "US",
        "post_url":     "/volar-us",
        "progress_url": "/volar-us/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "volar_stage2_ind",
        "label":        "VOLAR Stage 2 India",
        "market":       "IND",
        "post_url":     "/volar-ind",
        "progress_url": "/volar-ind/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "staircase_us",
        "label":        "Staircase US",
        "market":       "US",
        "post_url":     "/staircase-screener-us",
        "page_url":     "/staircase-screener-us",
        "progress_url": "/staircase-screener/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "staircase_ind",
        "label":        "Staircase India",
        "market":       "IND",
        "post_url":     "/staircase-screener-india",
        "page_url":     "/staircase-screener-india",
        "progress_url": "/staircase-screener/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "quant_us",
        "label":        "Quant US",
        "market":       "US",
        "post_url":     "/quant-screeners-us",
        "progress_url": "/quant-screeners-us/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "quant_ind",
        "label":        "Quant India",
        "market":       "IND",
        "post_url":     "/quant-screeners-ind",
        "progress_url": "/quant-screeners-ind/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "elliott_us",
        "label":        "Elliott Wave US",
        "market":       "US",
        "post_url":     "/elliott-wave-screener-us",
        "page_url":     "/elliott-wave-screener-us",
        "progress_url": "/elliott-wave-screener-us/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {"use_default": "1"},
        "enabled":      True,
    },
    {
        "id":           "elliott_ind",
        "label":        "Elliott Wave India",
        "market":       "IND",
        "post_url":     "/elliott-wave-screener-ind",
        "page_url":     "/elliott-wave-screener-ind",
        "progress_url": "/elliott-wave-screener-ind/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {"use_default": "1"},
        "enabled":      True,
    },
    # ── Delivery India (IND only — no US pair) ────────────────────────────────
    {
        "id":           "delivery_ind",
        "label":        "Delivery Surge India",
        "market":       "IND",
        "post_url":     "/delivery-surge-screener",
        "progress_url": "/delivery-surge-screener/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── IBD SmartSelect ────────────────────────────────────────────────────────
    {
        "id":           "ibd_us",
        "label":        "IBD SmartSelect US",
        "market":       "US",
        "post_url":     "/ibd-smartselect-scan",
        "progress_url": "/ibd-smartselect-scan/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "ibd_ind",
        "label":        "IBD SmartSelect India",
        "market":       "IND",
        "post_url":     "/ibd-smartselect-india-scan",
        "progress_url": "/ibd-smartselect-india-scan/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── Minervini Template ─────────────────────────────────────────────────────
    {
        "id":           "minervini_us",
        "label":        "Minervini Template US",
        "market":       "US",
        "post_url":     "/minervini-us",
        "progress_url": "/minervini-us/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "minervini_ind",
        "label":        "Minervini Template India",
        "market":       "IND",
        "post_url":     "/minervini-ind",
        "progress_url": "/minervini-ind/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── Momentum Entry Scanner ─────────────────────────────────────────────────
    {
        "id":           "momentum_scanner_us",
        "label":        "Momentum Entry Scanner US",
        "market":       "US",
        "post_url":     "/momentum-scanner-us",
        "page_url":     "/momentum-scanner-us",
        "progress_url": "/momentum-scanner-us/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "momentum_scanner",
        "label":        "Momentum Entry Scanner",
        "market":       "IND",
        "post_url":     "/momentum-scanner",
        "page_url":     "/momentum-scanner",
        "progress_url": "/momentum-scanner/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── Stage2 Launchpad ───────────────────────────────────────────────────────
    {
        "id":           "stage2_launchpad_us",
        "label":        "Stage2 Launchpad US",
        "market":       "US",
        "post_url":     "/stage2-launchpad-us",
        "page_url":     "/stage2-launchpad-us",
        "progress_url": "/stage2-launchpad-us/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "stage2_launchpad_india",
        "label":        "Stage2 Launchpad India",
        "market":       "IND",
        "post_url":     "/stage2-launchpad-india",
        "page_url":     "/stage2-launchpad-india",
        "progress_url": "/stage2-launchpad-india/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── Adaptive RS 4D (US then IND — both share /adaptive-rs-4d/progress) ────
    {
        "id":           "adaptive_4d_us",
        "label":        "Adaptive RS 4D US",
        "market":       "US",
        "post_url":     "/adaptive-rs-4d-us",
        "page_url":     "/adaptive-rs-4d-us",
        "progress_url": "/adaptive-rs-4d/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "adaptive_4d_ind",
        "label":        "Adaptive RS 4D India",
        "market":       "IND",
        "post_url":     "/adaptive-rs-4d-india",
        "page_url":     "/adaptive-rs-4d-india",
        "progress_url": "/adaptive-rs-4d/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── TechFund Screener ─────────────────────────────────────────────────────
    {
        "id":           "techfund_us",
        "label":        "TechFund Screener US",
        "market":       "US",
        "post_url":     "/techfund-us",
        "progress_url": "/techfund-us/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "techfund_ind",
        "label":        "TechFund Screener India",
        "market":       "IND",
        "post_url":     "/techfund-ind",
        "progress_url": "/techfund-ind/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── EMA Squeeze (US then IND — both share /api/pattern/progress) ──────────
    {
        "id":           "pattern_us",
        "label":        "EMA Squeeze US",
        "market":       "US",
        "post_url":     "/api/pattern/suite-run",
        "page_url":     "/pattern-screener-us",
        "progress_url": "/api/pattern/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {"universe": "sp500"},
        "enabled":      True,
    },
    {
        "id":           "pattern_ind",
        "label":        "EMA Squeeze India",
        "market":       "IND",
        "post_url":     "/api/pattern/suite-run",
        "page_url":     "/pattern-screener-ind",
        "progress_url": "/api/pattern/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {"universe": "nifty500"},
        "enabled":      True,
    },
    # ── Candle Screener (US then IND — both share /candle-screener/progress) ──
    {
        "id":           "candle_us",
        "label":        "Candle Screener US",
        "market":       "US",
        "post_url":     "/api/candle-screener/suite-run",
        "page_url":     "/candle-screener-us",
        "progress_url": "/candle-screener/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {"market": "US", "timeframe": "daily"},
        "enabled":      True,
    },
    {
        "id":           "candle_ind",
        "label":        "Candle Screener India",
        "market":       "IND",
        "post_url":     "/api/candle-screener/suite-run",
        "page_url":     "/candle-screener-india",
        "progress_url": "/candle-screener/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {"market": "INDIA", "timeframe": "daily"},
        "enabled":      True,
    },
    # ── Qullamaggie ───────────────────────────────────────────────────────────
    {
        "id":           "qullamaggie_us",
        "label":        "Qullamaggie US",
        "market":       "US",
        "post_url":     "/qullamaggie-us",
        "page_url":     "/qullamaggie-us",
        "progress_url": "/qullamaggie/progress/US",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {"use_default": "1"},
        "enabled":      True,
    },
    {
        "id":           "qullamaggie_ind",
        "label":        "Qullamaggie India",
        "market":       "IND",
        "post_url":     "/qullamaggie-india",
        "page_url":     "/qullamaggie-india",
        "progress_url": "/qullamaggie/progress/IND",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {"use_default": "1"},
        "enabled":      True,
    },
    # ── Orphan jobs (no matching pair) ────────────────────────────────────────
    {
        "id":           "us_vol_surge",
        "label":        "US Volume Surge",
        "market":       "US",
        "post_url":     "/us-vol/us-volume-surge-screener",
        "progress_url": "/us-vol/us-volume-surge-screener/progress",
        "running_key":  "active",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "ll_lh_ind",
        "label":        "LL-LH India (Stage 3)",
        "market":       "IND",
        "post_url":     "/ll-lh-india",
        "progress_url": "/ll-lh-india/progress",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    # ── RSI Breakout & Rocket Stocks ──────────────────────────────────────────
    {
        "id":           "rsi_us",
        "label":        "RSI Breakout US",
        "market":       "US",
        "post_url":     "/rsi-breakout-us",
        "page_url":     "/rsi-breakout-us",
        "progress_url": "/rsi-breakout/progress/US",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "rsi_ind",
        "label":        "RSI Breakout India",
        "market":       "IND",
        "post_url":     "/rsi-breakout-india",
        "page_url":     "/rsi-breakout-india",
        "progress_url": "/rsi-breakout/progress/IND",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "rocket_us",
        "label":        "Rocket Stocks US",
        "market":       "US",
        "post_url":     "/rocket-stocks",
        "page_url":     "/rocket-stocks",
        "progress_url": "/rocket-stocks/progress?market=US",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
    {
        "id":           "rocket_ind",
        "label":        "Rocket Stocks India",
        "market":       "IND",
        "post_url":     "/rocket-stocks-india",
        "page_url":     "/rocket-stocks-india",
        "progress_url": "/rocket-stocks/progress?market=IND",
        "running_key":  "running",
        "async_scan":   True,
        "form":         {},
        "enabled":      True,
    },
]

DEFAULT_CONFIG = {
    "gap_seconds":       30,       # wait between each job
    "auto_enabled":      False,    # APScheduler auto-run
    "auto_hour":         16,       # 4 PM
    "auto_minute":       30,       # :30
    "auto_days":         "mon-fri",
    "parallel_lanes":    True,     # run US and India jobs side by side (guarded by the lock rules below)
    "jobs":              DEFAULT_JOBS,
}


# ── Config helpers ────────────────────────────────────────────────────────────

def _load_config() -> dict:
    if os.path.exists(_CONFIG_PATH):
        try:
            with open(_CONFIG_PATH) as f:
                cfg = json.load(f)
            # Merge with defaults (handles new keys added in updates)
            for k, v in DEFAULT_CONFIG.items():
                cfg.setdefault(k, v)
            # Ensure all default jobs exist and sync structural fields
            _RUNTIME_KEYS = {"enabled"}
            default_by_id = {dj['id']: dj for dj in DEFAULT_JOBS}
            existing_ids = {j['id'] for j in cfg.get('jobs', [])}
            for job in cfg.get('jobs', []):
                dj = default_by_id.get(job['id'])
                if dj:
                    for k, v in dj.items():
                        if k not in _RUNTIME_KEYS:
                            job[k] = v
            for dj in DEFAULT_JOBS:
                if dj['id'] not in existing_ids:
                    cfg['jobs'].append(dj)
            # Prune jobs that no longer exist in DEFAULT_JOBS
            cfg['jobs'] = [j for j in cfg['jobs'] if j['id'] in default_by_id]
            return cfg
        except (json.JSONDecodeError, OSError):
            pass
    return dict(DEFAULT_CONFIG)


def _save_config(cfg: dict):
    with open(_CONFIG_PATH, 'w') as f:
        json.dump(cfg, f, indent=2)


# ── Run log ───────────────────────────────────────────────────────────────────

def _load_log() -> list:
    if os.path.exists(_LOG_PATH):
        try:
            with open(_LOG_PATH) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return []


def _append_log(entry: dict):
    log_entries = _load_log()
    log_entries.insert(0, entry)
    log_entries = log_entries[:10]   # keep last 10 runs
    with open(_LOG_PATH, 'w') as f:
        json.dump(log_entries, f)


# ── Server-side sequential runner (used by APScheduler / API trigger) ─────────
# The browser JS runner does the same thing client-side via fetch().
# This server-side runner is used for scheduled / API-triggered runs.

_suite_lock = threading.Lock()
_suite_running = False

# Live state of a server-side (scheduled) run, read by the Scan Suite page via /scan-suite/server-run-status
_run_state = {"running": False, "triggered_by": "", "started_at": "", "started_ts": 0.0, "phase": "idle",
              "total": 0, "done": 0, "jobs": {}, "last_activity": 0.0, "finished_at": ""}
_run_state_lock = threading.Lock()


def _rs_update(**kw):
    with _run_state_lock:
        _run_state.update(kw)
        _run_state["last_activity"] = time.time()


def _rs_job(jid, status, finished=False):
    with _run_state_lock:
        _run_state["jobs"][jid] = status
        if finished:
            _run_state["done"] = sum(1 for v in _run_state["jobs"].values() if v in ("done", "error"))
        _run_state["last_activity"] = time.time()


# ── Parallel US / India lanes: which jobs must NOT overlap ────────────────────
# Both lanes run side by side, but a job takes one lock (if it has one) so that:
#   "net"     jobs that call yfinance themselves (not only the shared cache) run one at a
#             time across BOTH lanes, exactly like before, so Yahoo never sees more traffic
#   "fam:<x>" the US and India version of a screener that shares one module-level
#             progress / state object can't run at the same time (their status would mix)
# Everything else reads the already-warmed local cache and runs freely in parallel.
_NET_FAMILIES    = {"stage2", "trendline", "ibd", "techfund", "hh_hl", "volar_stage2",
                    "candle", "qullamaggie", "rocket", "avolar"}
_SHARED_FAMILIES = {"vcp", "universal", "ma", "adaptive_4d", "staircase", "pattern"}


def _job_family(jid):
    return (jid.replace('_scanner_us', '_scanner')
               .removesuffix('_us').removesuffix('_ind')
               .removesuffix('_india').removesuffix('_usa'))


def _job_lock_key(jid):
    fam = _job_family(jid)
    if fam in _NET_FAMILIES:
        return "net"
    if fam in _SHARED_FAMILIES:
        return "fam:" + fam
    return None


# ── Price warm-up (runs once before the jobs) ─────────────────────────────────
_prefetch_state = {"running": False, "msg": "", "pct": 0, "result": None, "market": "", "done": 0, "total": 0}

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data")
_UNIVERSE_FILES = {
    "India": ["nifty_750.csv", "ind_niftytotalmarket_list_750.csv", "nifty_500.csv"],
    "US":    ["sp500.csv", "snp500.csv"],
}


def _universe_symbols(market):
    """Cache-format symbols for the suite's standard universes (None = no restriction)."""
    import csv
    out = set()
    for fn in _UNIVERSE_FILES[market]:
        path = os.path.join(_DATA_DIR, fn)
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                rd = csv.DictReader(f)
                cols = {(c or "").strip().lower(): c for c in (rd.fieldnames or [])}
                key = cols.get("symbol") or cols.get("ticker") or (rd.fieldnames or [None])[0]
                for row in rd:
                    s = (row.get(key) or "").strip().upper()
                    if s:
                        out.add(s + ".NS" if market == "India" and not s.endswith(".NS") else s)
        except Exception as e:
            log.warning(f"[Suite] Universe file {fn} unreadable: {e}")
    return out or None


def _prefetch_prices():
    """
    Refresh stale, already-cached symbols for the suite's standard universes (Nifty
    750/500 and S&P 500) in bounded-parallel batches, so the jobs read warm data.
    cfg "prefetch_scope": "universe" (default) or "all_cached" (every symbol ever cached).
    Purely an optimisation: anything not refreshed here is fetched by the normal path as
    before, and any error here is logged and ignored.
    """
    from app.services.market_data_cache import ind_cache, us_cache
    scope = _load_config().get("prefetch_scope", "universe")
    _prefetch_state.update({"running": True, "msg": "Refreshing prices…", "pct": 0,
                            "result": None, "market": "", "done": 0, "total": 0})
    out = {}
    try:
        for name, cache, lo, hi in (("India", ind_cache, 0, 50), ("US", us_cache, 50, 100)):
            def _cb(i, total, sym, _n=name, _lo=lo, _hi=hi):
                pct = _lo + (_hi - _lo) * (i / total if total else 1)
                _prefetch_state.update({"msg": f"Refreshing {_n} prices… ({i}/{total})",
                                        "pct": int(pct), "market": _n, "done": i, "total": total})
            try:
                only = _universe_symbols(name) if scope == "universe" else None
                out[name] = cache.prefetch_daily_stale(progress_callback=_cb, only_symbols=only)
                out[name]["universe"] = len(only) if only else None
                log.info(f"[Suite] Price warm-up {name}: {out[name]}")
            except Exception as e:
                out[name] = {"error": str(e)}
                log.warning(f"[Suite] Price warm-up {name} failed (jobs will fetch normally): {e}")
    finally:
        _prefetch_state.update({"running": False, "msg": "Prices refreshed", "pct": 100, "result": out})
    return out


def _wait_for_job(get_prog, max_seconds=900, min_wait=3, poll=1):
    """
    Poll a screener's progress dict until it stops being active.
    A job that was never seen running is only accepted as finished after min_wait
    seconds (slow thread start-up); one we saw running is accepted the moment it stops.
    Returns the last progress dict, or None on timeout.
    """
    t0 = time.time()
    seen = False
    while time.time() - t0 < max_seconds:
        prog = get_prog()
        active = prog.get("active", True)
        if active:
            seen = True
        elif seen or time.time() - t0 >= min_wait:
            return prog
        time.sleep(poll)
    return None


def _run_suite_server_side(base_url: str, csrf_token: str, triggered_by: str = "scheduler"):
    """
    Runs all enabled jobs sequentially, server-side.
    Used by APScheduler and the /suite/trigger-server-run API.
    base_url: the Flask app base URL e.g. http://localhost:5000
    csrf_token: a valid CSRF token obtained before the run starts
    """
    global _suite_running
    import urllib.request
    import urllib.parse

    cfg = _load_config()
    gap = int(cfg.get("gap_seconds", 30))
    jobs = [j for j in cfg.get("jobs", []) if j.get("enabled", True)]

    results = []
    started_at = datetime.now().strftime("%d-%b-%Y %H:%M:%S")

    for i, job in enumerate(jobs):
        jid    = job["id"]
        label  = job["label"]
        post_u = f"{base_url}{job['post_url']}"
        prog_u = f"{base_url}{job['progress_url']}"
        form   = dict(job.get("form", {}))
        form["csrf_token"] = csrf_token

        log.info(f"[Suite] Starting {label} ({i+1}/{len(jobs)})")

        # POST to start
        try:
            data = urllib.parse.urlencode(form).encode()
            req  = urllib.request.Request(post_u, data=data,
                                           headers={"Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                _ = resp.read()
        except Exception as e:
            log.warning(f"[Suite] POST failed for {label}: {e}")
            results.append({"job": jid, "label": label, "status": "post_failed", "error": str(e)})
            continue

        # Poll until done
        t0 = time.time()
        seen_running = False
        while time.time() - t0 < 900:   # max 15 min per job
            time.sleep(1)
            try:
                with urllib.request.urlopen(prog_u, timeout=10) as resp:
                    prog = json.loads(resp.read())
                if prog.get("active", True):
                    seen_running = True
                elif seen_running or time.time() - t0 >= 4:
                    stage = prog.get("stage", "done")
                    results.append({"job": jid, "label": label, "status": stage})
                    log.info(f"[Suite] {label} done — stage={stage}")
                    break
            except Exception:
                pass
        else:
            results.append({"job": jid, "label": label, "status": "timeout"})

        # Gap between jobs (except after last)
        if i < len(jobs) - 1:
            log.info(f"[Suite] Waiting {gap}s before next job…")
            time.sleep(gap)

    _append_log({
        "started_at":    started_at,
        "finished_at":   datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        "triggered_by":  triggered_by,
        "jobs_run":      len(results),
        "results":       results,
    })
    with _suite_lock:
        global _suite_running
        _suite_running = False
    log.info("[Suite] All jobs complete.")


# ── APScheduler setup ─────────────────────────────────────────────────────────

_scheduler  = None
_flask_app  = None   # stored by init_scheduler; used by screeners that need app context


def _should_run_scheduler():
    if os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
        return True
    reloader_on = any(a in ('--reload', '--debug') for a in sys.argv) or os.environ.get('FLASK_DEBUG') in ('1', 'true')
    return not reloader_on


def init_scheduler(app):
    """
    Call this from app/__init__.py after register_blueprint(scan_suite_bp).
    Only initialises if APScheduler is installed and auto_enabled=True in config.
    """
    global _scheduler, _flask_app
    _flask_app = app
    if not _HAS_SCHEDULER or not _should_run_scheduler():
        return

    cfg = _load_config()
    if not cfg.get("auto_enabled", False):
        return

    _scheduler = BackgroundScheduler()
    hour   = int(cfg.get("auto_hour", 16))
    minute = int(cfg.get("auto_minute", 30))
    days   = cfg.get("auto_days", "mon-fri")

    def _scheduled_run():
        global _suite_running
        with _suite_lock:
            if _suite_running:
                log.warning("[Suite] Scheduled run skipped — already running")
                return
            _suite_running = True

        # We need a CSRF token — in scheduled mode we bypass CSRF by using
        # the server-side runner which can be configured to skip CSRF if needed.
        # For simplicity, we call the run_scan functions directly.
        threading.Thread(target=_direct_run_all, daemon=True).start()

    _scheduler.add_job(
        _scheduled_run,
        trigger=CronTrigger(hour=hour, minute=minute, day_of_week=days),
        id="daily_scan_suite",
        replace_existing=True,
    )
    _scheduler.start()
    log.info(f"[Suite] APScheduler started — daily at {hour:02d}:{minute:02d} ({days})")


def _direct_run_all():
    """
    Calls each screener's run_scan() function directly (no HTTP, no CSRF).
    Used by the APScheduler so it works without a live browser session.
    """
    cfg  = _load_config()
    gap  = int(cfg.get("gap_seconds", 30))
    jobs = [j for j in cfg.get("jobs", []) if j.get("enabled", True)]

    results      = []
    started_at   = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    _rs_update(running=True, triggered_by="scheduler", started_at=started_at, started_ts=time.time(),
               phase="prices", total=len(jobs), done=0, finished_at="",
               jobs={j["id"]: "queued" for j in jobs})

    # Import run_scan functions lazily (avoids circular import at module load)
    from app.routes.stage2_screener_us    import run_scan as rs2_us, _get_active_source as _s2us_src
    from app.routes.stage2_india          import run_scan as rs2_ind, _get_active_source as _s2ind_src
    from app.routes.vcp_screener          import run_scan as rvcp
    from app.routes.trendline_screener    import run_scan as rtl, MARKET_CFG as TL_MARKET
    from app.routes.universal_screener    import run_scan as runiv
    from app.routes.ma_screener           import run_scan as rma, PREDEFINED_SCANS
    from app.routes.ibd_rating_engine_ind import run_scan as ribd_ind, _get_active_source as _ibd_ind_src
    from app.routes.momentum_scanner      import run_scan as rmomscan,    _get_active_source as _momscan_src
    from app.routes.momentum_scanner_us   import run_scan as rmomscan_us, _get_active_source as _momscan_us_src
    from app.routes.techfund_screener_india import (
        _run_scan as rtf_ind, _get_default_symbols as _tf_ind_syms, DEFAULT_FILTERS as TF_IND_DEF
    )
    from app.routes.techfund_screener_us import (
        _run_scan as rtf_us, _get_default_symbols as _tf_us_syms, DEFAULT_FILTERS as TF_US_DEF
    )
    from app.routes.minervini_us_screener import (
        _threaded_scan as _rmin_us, _get_active_source as _min_us_src
    )
    from app.routes.ll_lh_india import (
        _run_scan as _rll_lh, _get_active_source as _ll_lh_src
    )
    from app.routes.stage2_launchpad_us    import _run_scan as _rlaunchpad_us
    from app.routes.stage2_launchpad_india import _run_scan as _rlaunchpad_india
    from app.routes.adaptive_rs_4d_screener import (
        _run_scan as _r4d,
        fetch_nifty500_with_sectors as _4d_nifty,
        fetch_snp500_with_sectors   as _4d_snp,
    )
    # Bug 2 fix — handlers for previously-missing jobs
    from app.routes.hh_hl_us              import _run_scheduled as _run_sched_hh_us
    from app.routes.hh_hl_india           import _run_scheduled as _run_sched_hh_ind
    from app.routes.gap_volume_us_screener    import run_scan as rgap_us,  _get_active_source as _gap_us_src
    from app.routes.gap_volume_india_screener import run_scan as rgap_ind, _get_active_source as _gap_ind_src
    from app.routes.rs_roc_us_screener  import run_scan as rrs_roc_us
    from app.routes.rs_roc_ind_screener import run_scan as rrs_roc_ind, _get_active_source as _rs_roc_ind_src
    from app.routes.volar_stage2_us_screener  import run_scan_us as rvolar_us,  _get_active_source_us  as _volar_us_src
    from app.routes.volar_stage2_ind_screener import run_scan    as rvolar_ind, _get_active_source_ind as _volar_ind_src
    from app.routes.staircase_screener  import run_scan as rstairs
    from app.routes.quant_screeners_us  import run_scan as rquant_us,  _get_active_source as _quant_us_src
    from app.routes.quant_screeners     import run_scan as rquant_ind, _get_active_source as _quant_ind_src
    from app.routes.elliott_wave_screener_us import run_scan as relliott_us,  _get_active_source as _elliott_us_src
    from app.routes.elliott_wave_screener    import run_scan as relliott_ind, _get_active_source as _elliott_ind_src
    from app.routes.delivery_surge_screener  import run_scan as rdelivery, _get_active_source as _delivery_src
    from app.routes.ibd_rating_engine_us     import run_scan as ribd_us,   _get_active_source as _ibd_us_src
    from app.routes.minervini_ind_screener   import _threaded_scan as _rmin_ind, _get_active_source as _min_ind_src
    from app.routes.candle_screener          import _run_scheduled as _rcandle_scheduled
    from app.routes.qullamaggie_screener     import _threaded_scan as _rqull, _get_active_source as _qull_src
    from app.routes.us_volume_surge_screener import run_scan as rus_vol, _get_active_source as _us_vol_src
    from app.routes.rsi_breakout_screener import (
        _threaded_scan as _rsi_threaded, _get_active_source as _rsi_src, _get_progress as _rsi_prog,
    )
    from app.routes.rocket_stocks import start_scheduled as _rocket_start, _get as _rocket_prog
    from app.routes.adaptive_volar_us_scr import (
        run_scan as ravolar_us, _get_active_source as _avolar_us_src,
        _read_ticker_file as _avolar_us_read, _get_progress as _avolar_us_prog,
    )
    from app.routes.adaptive_volar_ind_scr import (
        run_scan as ravolar_ind, _get_progress as _avolar_ind_prog, read_symbols_file as _avolar_ind_read,
        _get_active_source as _avolar_ind_src,
    )
    from app.routes.pattern_screener import (
        _run_scan as _rpat_run, _load_nifty500 as _pat_nifty, _load_sp500 as _pat_sp500,
    )
    # Module references for _PROG_FN (Bug 4 fix — moved before loop)
    from app.routes import (
        stage2_screener_us, stage2_india, vcp_screener, trendline_screener,
        universal_screener, ma_screener, ibd_rating_engine_ind,
        momentum_scanner, momentum_scanner_us, techfund_screener_india,
        techfund_screener_us, pattern_screener, minervini_us_screener,
        ll_lh_india, stage2_launchpad_us, stage2_launchpad_india,
        adaptive_rs_4d_screener,
    )
    from app.routes import hh_hl_us          as _m_hh_us
    from app.routes import hh_hl_india        as _m_hh_ind
    from app.routes import gap_volume_us_screener    as _m_gap_us
    from app.routes import gap_volume_india_screener as _m_gap_ind
    from app.routes import rs_roc_us_screener  as _m_rs_roc_us
    from app.routes import rs_roc_ind_screener as _m_rs_roc_ind
    from app.routes import volar_stage2_us_screener  as _m_volar_us
    from app.routes import volar_stage2_ind_screener as _m_volar_ind
    from app.routes import staircase_screener  as _m_stairs
    from app.routes import quant_screeners_us  as _m_quant_us
    from app.routes import quant_screeners     as _m_quant_ind
    from app.routes import elliott_wave_screener_us as _m_elliott_us
    from app.routes import elliott_wave_screener    as _m_elliott_ind
    from app.routes import delivery_surge_screener  as _m_delivery
    from app.routes import ibd_rating_engine_us     as _m_ibd_us
    from app.routes import minervini_ind_screener   as _m_min_ind
    from app.routes import candle_screener          as _m_candle
    from app.routes import qullamaggie_screener     as _m_qull
    from app.routes import us_volume_surge_screener as _m_us_vol

    def _avolar_us_args():
        path, name, _ = _avolar_us_src()
        return (_avolar_us_read(path), name)

    def _avolar_ind_args():
        path, name, _ = _avolar_ind_src()
        return (_avolar_ind_read(path), name)

    _DIRECT = {
        "rsi_us":          lambda: threading.Thread(target=_rsi_threaded, args=("US",) + tuple(_rsi_src("US")[:2]), daemon=True).start(),
        "rsi_ind":         lambda: threading.Thread(target=_rsi_threaded, args=("IND",) + tuple(_rsi_src("IND")[:2]), daemon=True).start(),
        "rocket_us":       lambda: _rocket_start("US"),
        "rocket_ind":      lambda: _rocket_start("IND"),
        "avolar_us":       lambda: threading.Thread(target=ravolar_us, args=_avolar_us_args(), daemon=True).start(),
        "avolar_ind":      lambda: threading.Thread(target=ravolar_ind, args=_avolar_ind_args(), daemon=True).start(),
        "stage2_us":       lambda: threading.Thread(target=rs2_us, args=_s2us_src()[:2], daemon=True).start(),
        "stage2_ind":      lambda: threading.Thread(target=rs2_ind, args=_s2ind_src()[:2], daemon=True).start(),
        "vcp_us":          lambda: threading.Thread(target=rvcp, args=("US",), daemon=True).start(),
        "vcp_ind":         lambda: threading.Thread(target=rvcp, args=("IND",), daemon=True).start(),
        "trendline_us":    lambda: threading.Thread(target=rtl, args=("US",    TL_MARKET["US"]["default_label"],    _flask_app), daemon=True).start(),
        "trendline_ind":   lambda: threading.Thread(target=rtl, args=("INDIA", TL_MARKET["INDIA"]["default_label"], _flask_app), daemon=True).start(),
        "universal_us":    lambda: threading.Thread(target=runiv, args=("US",  {"name":"Daily Suite","fixed_filters":{},"ma_rules":[]}), daemon=True).start(),
        "universal_ind":   lambda: threading.Thread(target=runiv, args=("IND", {"name":"Daily Suite","fixed_filters":{},"ma_rules":[]}), daemon=True).start(),
        "ma_us":           lambda: threading.Thread(target=rma, args=("US",  PREDEFINED_SCANS.get("bullish_ema_alignment",{}).get("rules",[]), "Daily MA"), daemon=True).start(),
        "ma_ind":          lambda: threading.Thread(target=rma, args=("IND", PREDEFINED_SCANS.get("bullish_ema_alignment",{}).get("rules",[]), "Daily MA"), daemon=True).start(),
        "ibd_ind":         lambda: threading.Thread(target=ribd_ind, args=_ibd_ind_src()[:2], daemon=True).start(),
        "momentum_scanner_us": lambda: threading.Thread(target=rmomscan_us, args=_momscan_us_src()[:2], daemon=True).start(),
        "momentum_scanner":    lambda: threading.Thread(target=rmomscan,    args=_momscan_src()[:2],    daemon=True).start(),
        "techfund_ind":    lambda: threading.Thread(target=rtf_ind, args=(_tf_ind_syms(), "Nifty 500 Default", TF_IND_DEF.copy()), daemon=True).start(),
        "techfund_us":     lambda: threading.Thread(target=rtf_us,  args=(_tf_us_syms(),  "S&P 500 Default",  TF_US_DEF.copy()),  daemon=True).start(),
        "minervini_us":    lambda: threading.Thread(target=_rmin_us, args=_min_us_src()[:2], daemon=True).start(),
        "ll_lh_ind":       lambda: threading.Thread(target=_rll_lh, args=_ll_lh_src()[:2], daemon=True).start(),
        "stage2_launchpad_us":    lambda: threading.Thread(target=_rlaunchpad_us, daemon=True).start(),
        "stage2_launchpad_india": lambda: threading.Thread(target=_rlaunchpad_india, daemon=True).start(),
        # Bug 1 fix — split into separate US and IND keys; old "adaptive_4d" key removed
        "adaptive_4d_ind": lambda: threading.Thread(target=_r4d, args=(_4d_nifty()[:100], "INDIA", "Nifty 500 Default"), daemon=True).start(),
        "adaptive_4d_us":  lambda: threading.Thread(target=_r4d, args=(_4d_snp()[:100],   "US",    "S&P 500 Default"),   daemon=True).start(),
        # Bug 2 fix — handlers for previously-missing jobs
        "hh_hl_us":        lambda: _run_sched_hh_us(),
        "hh_hl_ind":       lambda: _run_sched_hh_ind(),
        "gap_us":          lambda: threading.Thread(target=rgap_us,  args=_gap_us_src()[:2], daemon=True).start(),
        "gap_ind":         lambda: threading.Thread(target=rgap_ind, args=_gap_ind_src()[:2], daemon=True).start(),
        "rs_roc_us":       lambda: threading.Thread(target=rrs_roc_us, daemon=True).start(),
        "rs_roc_ind":      lambda: threading.Thread(target=rrs_roc_ind, args=_rs_roc_ind_src()[:2], daemon=True).start(),
        "volar_stage2_us":  lambda: threading.Thread(target=rvolar_us,  args=_volar_us_src()[:2],  daemon=True).start(),
        "volar_stage2_ind": lambda: threading.Thread(target=rvolar_ind, args=_volar_ind_src()[:2], daemon=True).start(),
        "staircase_us":    lambda: threading.Thread(target=rstairs, args=("US",),  daemon=True).start(),
        "staircase_ind":   lambda: threading.Thread(target=rstairs, args=("IND",), daemon=True).start(),
        "quant_us":        lambda: threading.Thread(target=rquant_us,  args=_quant_us_src()[:2],  daemon=True).start(),
        "quant_ind":       lambda: threading.Thread(target=rquant_ind, args=_quant_ind_src()[:2], daemon=True).start(),
        "elliott_us":      lambda: threading.Thread(target=relliott_us,  args=_elliott_us_src()[:2],  daemon=True).start(),
        "elliott_ind":     lambda: threading.Thread(target=relliott_ind, args=_elliott_ind_src()[:2], daemon=True).start(),
        "delivery_ind":    lambda: threading.Thread(target=rdelivery, args=_delivery_src()[:2], daemon=True).start(),
        "ibd_us":          lambda: threading.Thread(target=ribd_us, args=_ibd_us_src()[:2], daemon=True).start(),
        "minervini_ind":   lambda: threading.Thread(target=_rmin_ind, args=_min_ind_src()[:2], daemon=True).start(),
        "candle_us":       lambda: _rcandle_scheduled("US"),
        "candle_ind":      lambda: _rcandle_scheduled("IND"),
        "qullamaggie_us":  lambda: threading.Thread(target=_rqull, args=("US",)  + tuple(_qull_src("US")[:2]),  daemon=True).start(),
        "qullamaggie_ind": lambda: threading.Thread(target=_rqull, args=("IND",) + tuple(_qull_src("IND")[:2]), daemon=True).start(),
        "us_vol_surge":    lambda: threading.Thread(target=rus_vol, args=_us_vol_src()[:2], daemon=True).start(),
        "pattern_us":      lambda: threading.Thread(target=_rpat_run, args=(_pat_sp500(), "S&P 500 Default",   "US",    {"comp_pct":2.5,"lookback":40,"max_bars_since":20,"max_ext_pct":20.0}, "S&P 500 Default"),   daemon=True).start(),
        "pattern_ind":     lambda: threading.Thread(target=_rpat_run, args=(_pat_nifty(), "Nifty 500 Default", "INDIA", {"comp_pct":2.5,"lookback":40,"max_bars_since":20,"max_ext_pct":20.0}, "Nifty 500 Default"), daemon=True).start(),
    }

    # Bug 4 fix — _PROG_FN moved before the for-loop (was rebuilt every iteration)
    _PROG_FN = {
        "stage2_us":       stage2_screener_us._get_progress,
        "stage2_ind":      stage2_india._get_progress,
        "vcp_us":          vcp_screener._get,
        "vcp_ind":         vcp_screener._get,
        "trendline_us":    trendline_screener._get,
        "trendline_ind":   trendline_screener._get,
        "universal_us":    universal_screener._get,
        "universal_ind":   universal_screener._get,
        "ma_us":           ma_screener._get,
        "ma_ind":          ma_screener._get,
        "ibd_ind":         ibd_rating_engine_ind._get_progress,
        "momentum_scanner_us": momentum_scanner_us._get_progress,
        "momentum_scanner":    momentum_scanner._get_progress,
        "rsi_us":          lambda: {"active": _rsi_prog("US").get("running", False), **_rsi_prog("US")},
        "rsi_ind":         lambda: {"active": _rsi_prog("IND").get("running", False), **_rsi_prog("IND")},
        "rocket_us":       lambda: {"active": _rocket_prog("US").get("running", False), **_rocket_prog("US")},
        "rocket_ind":      lambda: {"active": _rocket_prog("IND").get("running", False), **_rocket_prog("IND")},
        "avolar_us":       _avolar_us_prog,
        "avolar_ind":      _avolar_ind_prog,
        "techfund_ind":    lambda: {"active": techfund_screener_india._progress.get("running", False), **techfund_screener_india._progress},
        "techfund_us":     lambda: {"active": techfund_screener_us._progress.get("running", False), **techfund_screener_us._progress},
        "minervini_us":    lambda: {"active": minervini_us_screener._progress.get("running", False), **minervini_us_screener._progress},
        "ll_lh_ind":       lambda: {"active": ll_lh_india._progress.get("running", False), **ll_lh_india._progress},
        "stage2_launchpad_us":    lambda: {"active": stage2_launchpad_us._progress.get("running", False),    **stage2_launchpad_us._progress},
        "stage2_launchpad_india": lambda: {"active": stage2_launchpad_india._progress.get("running", False), **stage2_launchpad_india._progress},
        # Bug 1 fix — corrected key names
        "adaptive_4d_ind": lambda: {"active": adaptive_rs_4d_screener._progress.get("running", False), **adaptive_rs_4d_screener._progress},
        "adaptive_4d_us":  lambda: {"active": adaptive_rs_4d_screener._progress.get("running", False), **adaptive_rs_4d_screener._progress},
        # Bug 2 fix — entries for previously-missing jobs
        "hh_hl_us":        lambda: {"active": _m_hh_us._progress.get("running", False),    **_m_hh_us._progress},
        "hh_hl_ind":       lambda: {"active": _m_hh_ind._progress.get("running", False),   **_m_hh_ind._progress},
        "gap_us":          lambda: dict(_m_gap_us._PROG),
        "gap_ind":         lambda: dict(_m_gap_ind._SCAN_PROGRESS),
        "rs_roc_us":       lambda: dict(_m_rs_roc_us._SCAN_PROGRESS),
        "rs_roc_ind":      lambda: dict(_m_rs_roc_ind._SCAN_PROGRESS),
        "volar_stage2_us":  lambda: dict(_m_volar_us._SCAN_PROGRESS),
        "volar_stage2_ind": lambda: dict(_m_volar_ind.SCAN_PROGRESS),
        "staircase_us":    lambda: dict(_m_stairs._PROG),
        "staircase_ind":   lambda: dict(_m_stairs._PROG),
        "quant_us":        lambda: dict(_m_quant_us._SCAN_PROGRESS),
        "quant_ind":       lambda: dict(_m_quant_ind._SCAN_PROGRESS),
        "elliott_us":      lambda: dict(_m_elliott_us._SCAN_PROGRESS),
        "elliott_ind":     lambda: dict(_m_elliott_ind._SCAN_PROGRESS),
        "delivery_ind":    lambda: dict(_m_delivery._PROG),
        "ibd_us":          lambda: dict(_m_ibd_us._PROG),
        "minervini_ind":   lambda: {"active": _m_min_ind._progress.get("running", False),  **_m_min_ind._progress},
        "candle_us":       lambda: {"active": _m_candle._progress.get("running", False),   **_m_candle._progress},
        "candle_ind":      lambda: {"active": _m_candle._progress.get("running", False),   **_m_candle._progress},
        "qullamaggie_us":  lambda: {"active": _m_qull._progress_us.get("running", False),  **_m_qull._progress_us},
        "qullamaggie_ind": lambda: {"active": _m_qull._progress_ind.get("running", False), **_m_qull._progress_ind},
        "us_vol_surge":    lambda: dict(_m_us_vol._PROG),
        "pattern_us":      lambda: {"active": pattern_screener._state.get("running", False), **pattern_screener._state},
        "pattern_ind":     lambda: {"active": pattern_screener._state.get("running", False), **pattern_screener._state},
    }

    try:
        _prefetch_prices()
    except Exception as e:
        log.warning(f"[Suite] Price warm-up skipped: {e}")
    _rs_update(phase="jobs")

    results_lock = threading.Lock()
    run_locks    = {}
    run_locks_guard = threading.Lock()

    def _lock_for(jid):
        key = _job_lock_key(jid)
        if key is None:
            return None
        with run_locks_guard:
            return run_locks.setdefault(key, threading.Lock())

    def _add(entry):
        with results_lock:
            results.append(entry)

    def _run_one(i, job, use_gap):
        jid   = job["id"]
        label = job["label"]
        fn    = _DIRECT.get(jid)
        if fn is None:
            _add({"job": jid, "label": label, "status": "no_handler"})
            _rs_job(jid, "error", True)
            return

        lk = _lock_for(jid)
        if lk is not None:
            _rs_job(jid, "waiting")
            lk.acquire()
        try:
            log.info(f"[Suite] Starting {label} ({i+1}/{len(jobs)})")
            _rs_job(jid, "running")
            try:
                fn()  # starts background thread
            except Exception as e:
                log.warning(f"[Suite] {label} start failed: {e}")
                _add({"job": jid, "label": label, "status": "error", "error": str(e)})
                _rs_job(jid, "error", True)
                return

            # Poll the screener's own progress dict
            get_prog = _PROG_FN.get(jid)
            prog = _wait_for_job(get_prog) if get_prog else None
            if prog is not None:
                entry = {"job": jid, "label": label, "status": prog.get("stage", "done")}
                if prog.get("error"):
                    entry["error"] = str(prog["error"])
                    log.warning(f"[Suite] {label} error: {prog['error']}")
                _add(entry)
                _rs_job(jid, "error" if entry.get("error") or entry["status"] == "error" else "done", True)
            else:
                _add({"job": jid, "label": label, "status": "timeout"})
                _rs_job(jid, "error", True)
        finally:
            if lk is not None:
                lk.release()

        log.info(f"[Suite] {label} done.")
        if use_gap and i < len(jobs) - 1:
            time.sleep(gap)

    if cfg.get("parallel_lanes", True):
        lanes = {"US": [], "IND": []}
        for i, job in enumerate(jobs):
            lanes["US" if job.get("market") == "US" else "IND"].append((i, job))

        def _lane(items):
            for i, job in items:
                try:
                    _run_one(i, job, False)
                except Exception as e:           # a lane must never die on one job
                    log.warning(f"[Suite] {job['label']} lane error: {e}")
                    _add({"job": job["id"], "label": job["label"], "status": "error", "error": str(e)})

        threads = [threading.Thread(target=_lane, args=(items,), daemon=True) for items in lanes.values() if items]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    else:
        for i, job in enumerate(jobs):
            _run_one(i, job, True)

    _append_log({
        "started_at":   started_at,
        "finished_at":  datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        "triggered_by": "scheduler",
        "jobs_run":     len(results),
        "results":      results,
    })
    with _suite_lock:
        global _suite_running
        _suite_running = False
    _rs_update(running=False, phase="finished", finished_at=datetime.now().strftime("%d-%b-%Y %H:%M:%S"))
    log.info("[Suite] Scheduled run complete.")


# ── Routes ────────────────────────────────────────────────────────────────────

def _build_paired_jobs(jobs):
    """
    Group jobs into pairs by matching _us / _ind suffix variants.
    Returns a list of dicts: {label, us, ind}
    where label is the shared scanner name, us/ind are job dicts or None.
    Unpaired jobs (no counterpart) are included with the missing side as None.
    """
    us_map  = {}
    ind_map = {}
    order   = []  # track insertion order for display
    for j in jobs:
        jid  = j['id']
        # Derive a canonical key by stripping market suffixes
        key = (jid
               .replace('_scanner_us', '_scanner')  # momentum_scanner_us → momentum_scanner
               .replace('_scanner',    '_scanner')   # keep momentum_scanner as-is
               .removesuffix('_us')
               .removesuffix('_ind')
               .removesuffix('_india')
               .removesuffix('_usa'))
        if j['market'] == 'US':
            if key not in us_map:
                order.append(key)
            us_map[key] = j
        else:
            if key not in ind_map and key not in us_map:
                order.append(key)
            ind_map[key] = j

    seen = set()
    paired   = []
    unpaired = []
    for j in jobs:
        jid = j['id']
        key = (jid
               .replace('_scanner_us', '_scanner')
               .replace('_scanner',    '_scanner')
               .removesuffix('_us')
               .removesuffix('_ind')
               .removesuffix('_india')
               .removesuffix('_usa'))
        if key in seen:
            continue
        seen.add(key)
        us  = us_map.get(key)
        ind = ind_map.get(key)
        raw = (us or ind)['label']
        display_label = (raw
                         .replace(' US', '').replace(' India', '').replace(' IND', '')
                         .replace(' Ind', '').replace(' (US)', '').replace(' (India)', '')
                         .strip())
        entry = {'label': display_label, 'us': us, 'ind': ind, '_key': key}
        if us and ind:
            paired.append(entry)
        else:
            unpaired.append(entry)
    # Keep launchpad pair at the very bottom of the paired section
    paired.sort(key=lambda e: 1 if 'launchpad' in e['_key'] else 0)
    return paired + unpaired


@scan_suite_bp.route("/scan-suite")
def suite_view():
    cfg        = _load_config()
    run_log    = _load_log()
    paired     = _build_paired_jobs(cfg["jobs"])
    return render_template(
        "scan_suite.html",
        jobs          = cfg["jobs"],
        paired_jobs   = paired,
        gap_seconds   = cfg["gap_seconds"],
        auto_enabled  = cfg.get("auto_enabled", False),
        auto_hour     = cfg.get("auto_hour", 16),
        auto_minute   = cfg.get("auto_minute", 30),
        auto_days     = cfg.get("auto_days", "mon-fri"),
        has_scheduler = _HAS_SCHEDULER,
        parallel_lanes = bool(cfg.get("parallel_lanes", True)),
        job_locks     = {j["id"]: _job_lock_key(j["id"]) for j in cfg["jobs"]},
        run_log       = run_log,
        scheduler_active = bool(_scheduler and _scheduler.running if _HAS_SCHEDULER else False),
    )


@scan_suite_bp.route("/scan-suite/save-config", methods=["POST"])
def suite_save_config():
    cfg = _load_config()
    cfg["gap_seconds"]  = int(request.form.get("gap_seconds", 30))
    cfg["auto_enabled"] = request.form.get("auto_enabled") == "1"
    cfg["auto_hour"]    = int(request.form.get("auto_hour", 16))
    cfg["auto_minute"]  = int(request.form.get("auto_minute", 30))
    cfg["auto_days"]    = request.form.get("auto_days", "mon-fri")

    # Job enable/disable
    for job in cfg["jobs"]:
        job["enabled"] = request.form.get(f"job_{job['id']}") == "1"

    _save_config(cfg)

    # Restart scheduler with new config if running (Bug 3 fix: also create when _scheduler is None)
    global _scheduler
    if _HAS_SCHEDULER:
        if _scheduler is None and cfg["auto_enabled"]:
            from apscheduler.schedulers.background import BackgroundScheduler
            _scheduler = BackgroundScheduler()
        if _scheduler:
            try:
                _scheduler.remove_job("daily_scan_suite")
            except Exception:
                pass
            if cfg["auto_enabled"]:
                _scheduler.add_job(
                    lambda: threading.Thread(target=_direct_run_all, daemon=True).start(),
                    trigger=CronTrigger(
                        hour=cfg["auto_hour"],
                        minute=cfg["auto_minute"],
                        day_of_week=cfg["auto_days"],
                    ),
                    id="daily_scan_suite",
                    replace_existing=True,
                )
                if not _scheduler.running:
                    _scheduler.start()
            log.info(f"[Suite] Config saved. Auto={cfg['auto_enabled']} {cfg['auto_hour']:02d}:{cfg['auto_minute']:02d}")

    return jsonify({"status": "ok", "gap_seconds": cfg["gap_seconds"]})


@scan_suite_bp.route("/scan-suite/run-log")
def suite_run_log():
    return jsonify(_load_log())


@scan_suite_bp.route("/scan-suite/log-run", methods=["POST"])
def suite_log_run():
    """Called by the browser JS runner after a manual suite completes."""
    data = request.get_json(silent=True) or {}
    entry = {
        "started_at":   data.get("started_at", "—"),
        "finished_at":  datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        "triggered_by": "manual",
        "jobs_run":     data.get("jobs_run", 0),
        "results":      data.get("results", []),
    }
    _append_log(entry)
    return jsonify({"status": "ok"})


@scan_suite_bp.route("/scan-suite/prefetch-prices", methods=["POST"])
def suite_prefetch_prices():
    """Browser runner calls this once before the first job; poll /prefetch-status."""
    if _prefetch_state.get("running"):
        return jsonify({"status": "already_running"})
    threading.Thread(target=_prefetch_prices, daemon=True).start()
    return jsonify({"status": "started"})


@scan_suite_bp.route("/scan-suite/server-run-status")
def suite_server_run_status():
    """Live state of a server-side (scheduled) run, so the page can show it without a browser-started run."""
    with _run_state_lock:
        st = dict(_run_state)
        st["jobs"] = dict(_run_state["jobs"])
    now = time.time()
    st["elapsed_s"]  = int(now - st["started_ts"]) if st["running"] and st["started_ts"] else 0
    st["idle_s"]     = int(now - st["last_activity"]) if st["running"] and st["last_activity"] else 0
    st["prefetch"]   = dict(_prefetch_state) if st["phase"] == "prices" else None
    return jsonify(st)


@scan_suite_bp.route("/scan-suite/prefetch-status")
def suite_prefetch_status():
    return jsonify(dict(_prefetch_state))


@scan_suite_bp.route("/scan-suite/config")
def suite_config_json():
    return jsonify(_load_config())