# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for TradingScreenerApp desktop executable.

Build command (from project root, with venv active):
    pyinstaller trading_screener.spec

Output: dist/TradingScreener/TradingScreener.exe
"""
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Collect all Flask-SQLAlchemy / SQLAlchemy dialect data
hiddenimports = (
    collect_submodules('sqlalchemy') +
    collect_submodules('flask_sqlalchemy') +
    collect_submodules('flask_login') +
    collect_submodules('flask_wtf') +
    collect_submodules('flask_caching') +
    collect_submodules('flask_mail') +
    collect_submodules('waitress') +
    collect_submodules('jinja2') +
    collect_submodules('markupsafe') +
    collect_submodules('wtforms') +
    collect_submodules('itsdangerous') +
    collect_submodules('werkzeug') +
    collect_submodules('webview') +
    collect_submodules('PIL') +
    [
        'sqlalchemy.dialects.sqlite',
        'webview.platforms.winforms',
        'clr',
        'app',
        'app.routes',
        'app.models',
        'app.models_analytics',
        'app.extensions',
        'app.utils',
        'app.logging_config',
        'config',
    ]
)

a = Analysis(
    ['launcher.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        ('app/templates', 'app/templates'),
        ('app/static',    'app/static'),
        ('data',          'data'),
        ('instance',      'instance'),
        ('uploads',       'uploads'),
        ('logs',          'logs'),
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['psycopg2', 'psycopg2_binary', 'pytest', 'pystray'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TradingScreener',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,          # no terminal window shown to the user
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='app/static/favicon.png',  # optional: replace with a .ico file
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TradingScreener',
)
