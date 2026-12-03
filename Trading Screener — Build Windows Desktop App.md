# Trading Screener — Build Windows Desktop App

This guide covers converting the Flask-based Trading Screener into a self-contained Windows desktop application that opens in its own native window (no browser required), and optionally wrapping it into a proper Windows installer.

## Overview

Stack used:

- **PyInstaller** — bundles the Python app + dependencies into a single folder exe
- **pywebview** — opens the Flask app in a native Windows window (Edge/WebView2) instead of a browser tab
- **Waitress** — production WSGI server that runs Flask inside the exe
- **Inno Setup** (optional) — creates a proper Windows installer with Start Menu and Desktop shortcuts

## Step 1 — Install pywebview

Open a terminal in the project root and activate the virtual environment:

```bash
.venv\Scripts\activate
pip install pywebview
```

## Step 2 — launcher.py (already updated in project)

The launcher.py file has been updated to use pywebview instead of webbrowser. It:

- Starts Waitress on http://127.0.0.1:5008 in a background thread
- Polls until the server is ready (no hardcoded sleep)
- Opens a native 1400×900 resizable window titled "Trading Screener"
- Exits the whole process cleanly when the window is closed

```python
"""
Desktop launcher for TradingScreenerApp.
Starts Waitress on localhost:5008, then opens the app in a native pywebview window.
"""
import sys
import os
import threading
import time

if getattr(sys, 'frozen', False):
    BASE_DIR = sys._MEIPASS
    os.chdir(os.path.dirname(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

HOST = "127.0.0.1"
PORT = 5008
APP_URL = f"http://{HOST}:{PORT}"

def _start_server():
    from waitress import serve
    from app import create_app
    flask_app = create_app()
    serve(flask_app, host=HOST, port=PORT, threads=8)

def _wait_for_server(timeout=15):
    import socket
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((HOST, PORT), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False

if __name__ == "__main__":
    server_thread = threading.Thread(target=_start_server, daemon=True)
    server_thread.start()
    _wait_for_server()

    import webview
    icon_path = os.path.join(BASE_DIR, "app", "static", "favicon.png")
    if not os.path.exists(icon_path):
        icon_path = None

    window = webview.create_window(
        title="Trading Screener",
        url=APP_URL,
        width=1400,
        height=900,
        min_size=(900, 600),
        resizable=True,
    )
    webview.start(icon=icon_path)
    os._exit(0)
```

## Step 3 — trading\_screener.spec (already updated in project)

Key changes made to the .spec file:

- Added `collect_submodules('webview')` to hiddenimports
- Added `'webview.platforms.winforms'` and `'clr'` to hiddenimports
- Removed pystray (added to excludes since it is no longer used)
- `console=False` keeps no terminal window visible to the user

```python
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
        'app', 'app.routes', 'app.models',
        'app.models_analytics', 'app.extensions',
        'app.utils', 'app.logging_config', 'config',
    ]
)
```

## Step 4 — Build the exe

From the project root with the virtual environment active:

```bash
.venv\Scripts\activate
pyinstaller trading_screener.spec
```

Output will be at:

```
dist\TradingScreener\TradingScreener.exe
```

> **Important:** Always distribute the entire `dist\TradingScreener\` folder, not just the .exe. All supporting DLLs and data files alongside it are required to run.

## Step 5 — Create a Windows Installer with Inno Setup (Optional)

This gives users a proper install experience: Start Menu entry, Desktop shortcut, and uninstall support via Windows Settings.

### 5a. Download Inno Setup

Free download: https://jrsoftware.org/isdl.php — install it on your machine.

### 5b. Convert favicon.png to favicon.ico

Inno Setup requires a .ico file for the installer icon. Convert your `app\static\favicon.png` using any free online tool (e.g. https://convertio.co) and save the result as `app\static\favicon.ico`.

### 5c. Create installer.iss in the project root

```ini
[Setup]
AppName=Trading Screener
AppVersion=1.0
DefaultDirName={autopf}\TradingScreener
DefaultGroupName=Trading Screener
OutputBaseFilename=TradingScreenerSetup
SetupIconFile=app\static\favicon.ico
Compression=lzma
SolidCompression=yes

[Files]
Source: "dist\TradingScreener\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Trading Screener"; Filename: "{app}\TradingScreener.exe"
Name: "{commondesktop}\Trading Screener"; Filename: "{app}\TradingScreener.exe"

[Run]
Filename: "{app}\TradingScreener.exe"; Description: "Launch Trading Screener"; Flags: nowait postinstall skipifsilent
```

### 5d. Build the installer

1. Open `installer.iss` in Inno Setup Compiler
2. Click **Build → Compile** (or press F9)
3. Output: `TradingScreenerSetup.exe` in the project root

## What the final app looks like

| Feature | Result |
| --- | --- |
| Window | Native Edge/WebView2 window — no browser chrome, no address bar |
| Taskbar | Shows "Trading Screener" with your app icon |
| Minimize / Maximize / Close | Standard Windows window controls |
| Close button | Shuts down the Flask server and exits cleanly |
| Installer | Start Menu shortcut + Desktop shortcut |
| Uninstall | Works via Windows Settings → Apps |
| WebView2 prerequisite | Already built into Windows 10 and Windows 11 |

## Troubleshooting

### Build fails with ModuleNotFoundError

Add the missing module to hiddenimports in `trading_screener.spec` and rebuild:

```python
# In the hiddenimports list inside trading_screener.spec:
'your.missing.module',
```

### Window opens but shows blank / error page

- The server may not have started in time. The `_wait_for_server()` function polls for 15 seconds — if your machine is slow, increase the timeout value.
- Check that the `instance/` folder (SQLite DB) is included in `datas` inside the .spec file.

### pywebview window does not open (clr / winforms error)

Install pythonnet which pywebview uses on Windows:

```bash
pip install pythonnet
```

Then rebuild with PyInstaller.

### favicon.ico not found during Inno Setup compile

Either convert `favicon.png` to `favicon.ico` and place it at `app\static\favicon.ico`, or remove the `SetupIconFile` line from `installer.iss` (the installer will use the default Inno Setup icon instead).
