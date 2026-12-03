import os
from dotenv import load_dotenv
load_dotenv()

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'trading-screener-local-secret-key-2024')

    # SQLite — no external database server required
    _DB_DIR = os.path.join(_BASE_DIR, 'data', 'user_data')
    os.makedirs(_DB_DIR, exist_ok=True)
    SQLALCHEMY_DATABASE_URI = f"sqlite:///{os.path.join(_DB_DIR, 'trading_screener.db')}"

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ECHO = False

    SESSION_COOKIE_SECURE = False
    REMEMBER_COOKIE_SECURE = False
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_NAME = 'session_app2'

    PROPAGATE_EXCEPTIONS = True
    LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO')

    MAIL_SERVER = os.getenv('MAIL_SERVER', 'localhost')
    MAIL_PORT = int(os.getenv('MAIL_PORT', '587'))
    MAIL_USE_TLS = os.getenv('MAIL_USE_TLS', 'False') == 'True'
    MAIL_USERNAME = os.getenv('MAIL_USERNAME')
    MAIL_PASSWORD = os.getenv('MAIL_PASSWORD')
    MAIL_DEFAULT_SENDER = os.getenv('MAIL_DEFAULT_SENDER')

    # # Add inside the Config class, after SQLALCHEMY_DATABASE_URI
    # ANALYTICS_DB_PATH = os.path.join(
    #     os.path.dirname(os.path.abspath(__file__)),
    #     'data', 'trading_analytics', 'trading_analytics.db'
    # )
    # SQLALCHEMY_BINDS = {
    #     'analytics': f"sqlite:///{ANALYTICS_DB_PATH}"
    # }

    # Add inside the Config class, after SQLALCHEMY_DATABASE_URI
    ANALYTICS_DB_DIR = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        'data', 'trading_analytics'
    )
    os.makedirs(ANALYTICS_DB_DIR, exist_ok=True)

    ANALYTICS_DB_PATH = os.path.join(ANALYTICS_DB_DIR, 'trading_analytics.db').replace('\\', '/')
    
    SQLALCHEMY_BINDS = {
        'analytics': f"sqlite:///{ANALYTICS_DB_PATH}"
    }