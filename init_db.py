"""
Run once to create all SQLite tables and apply incremental column migrations.
    python init_db.py
"""
import sqlite3
import re
from app import create_app
from app.extensions import db
import app.models            # noqa: F401 — registers all models
import app.models_analytics  # noqa: F401 — registers analytics models

app = create_app()

# Columns to add if missing: (table, column, sql_type)
_NEW_COLUMNS = [
    ("trades", "stop_loss",      "REAL"),
    ("trades", "target_1",       "REAL"),
    ("trades", "target_2",       "REAL"),
    ("trades", "signal_sources", "TEXT"),
    ("trades", "playbook_id",    "INTEGER"),
]

with app.app_context():
    db.create_all()

    # Get raw DB path from URI: sqlite:////absolute/path
    uri = app.config["SQLALCHEMY_DATABASE_URI"]
    db_path = re.sub(r'^sqlite:///+', '/', uri) if uri.startswith("sqlite:////") else uri.replace("sqlite:///", "")

    with sqlite3.connect(db_path) as conn:
        for table, col, col_type in _NEW_COLUMNS:
            existing = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
            if col not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
                print(f"   ➕ Added column: {table}.{col}")
            else:
                print(f"   ✔  Column exists: {table}.{col}")

    print("✅ All tables created / migrated in SQLite database.")
    print(f"   Location: {app.config['SQLALCHEMY_DATABASE_URI']}")
