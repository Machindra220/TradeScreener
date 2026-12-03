"""
Desktop launcher for TradingScreenerApp.
Starts Waitress on localhost:5008, then opens the app in a native pywebview window.
Closing the window shuts down the server cleanly.
"""
import sys
import os
import threading
import time

# When running as a PyInstaller bundle, patch the resource path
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
    """Block until the server is accepting connections (or timeout)."""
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
    # Start Flask/Waitress in a background daemon thread
    server_thread = threading.Thread(target=_start_server, daemon=True)
    server_thread.start()

    # Wait until the server is ready before opening the window
    _wait_for_server()

    import webview

    # Resolve icon path (works both in dev and bundled exe)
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

    # Start pywebview — this blocks until the window is closed
    webview.start(icon=icon_path)

    # Window closed → kill the process (takes down the daemon server thread too)
    os._exit(0)
