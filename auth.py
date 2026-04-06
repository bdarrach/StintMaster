"""
auth.py
Handles the browser-based OAuth-style login flow for Stint Master Desktop.
Opens a browser to the Stint Master auth page, spins up a local HTTP server
to catch the callback token, then exchanges it for user credentials.
"""

import json
import os
import threading
import webbrowser
import requests
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

CALLBACK_PORT = 9876
AUTH_URL = "https://698f3994d29a1e7a9aa0bb02.base44.app/desktop-auth?port={port}"
EXCHANGE_URL = "https://app.base44.com/api/apps/698f3994d29a1e7a9aa0bb02/functions/exchangeDesktopToken"
CONFIG_FILE = os.path.join(os.path.dirname(__file__), "config.json")


class _CallbackHandler(BaseHTTPRequestHandler):
    token_received = None

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/callback":
            params = parse_qs(parsed.query)
            token = params.get("token", [None])[0]
            if token:
                _CallbackHandler.token_received = token
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"""
                    <html><body style="font-family:sans-serif;text-align:center;padding:60px;background:#0f1117;color:#fff">
                    <h2 style="color:#10b981">&#x2705; Connected!</h2>
                    <p style="color:#9ca3af">You can close this window and return to Stint Master Desktop.</p>
                    </body></html>
                """)
            else:
                self.send_response(400)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass  # Suppress server logs


def _run_server(server):
    server.handle_request()  # Handle exactly one request then stop


def login(console) -> dict | None:
    """
    Opens browser to Stint Master login, waits for callback token,
    exchanges it for user credentials. Returns user dict or None on failure.
    """
    _CallbackHandler.token_received = None

    # Start local callback server
    try:
        server = HTTPServer(("localhost", CALLBACK_PORT), _CallbackHandler)
    except OSError:
        console.print(f"[red]Port {CALLBACK_PORT} is already in use. Close any other Stint Master instances and try again.[/red]")
        return None

    server_thread = threading.Thread(target=_run_server, args=(server,), daemon=True)
    server_thread.start()

    # Open browser
    auth_url = AUTH_URL.format(port=CALLBACK_PORT)
    console.print(f"\n[cyan]Opening browser for login...[/cyan]")
    console.print(f"[dim]If the browser doesn't open, visit: {auth_url}[/dim]\n")
    webbrowser.open(auth_url)

    # Wait for callback (up to 3 minutes)
    console.print("[dim]Waiting for login... (press Ctrl+C to cancel)[/dim]")
    server_thread.join(timeout=180)

    token = _CallbackHandler.token_received
    if not token:
        console.print("[red]Login timed out or was cancelled.[/red]")
        return None

    # Exchange token for user info
    console.print("[dim]Verifying credentials...[/dim]")
    try:
        r = requests.post(EXCHANGE_URL, json={"token": token}, timeout=10)
        if r.status_code == 200:
            data = r.json()
            if data.get("ok"):
                return data
            else:
                console.print(f"[red]Token exchange failed: {data.get('error')}[/red]")
                return None
        else:
            console.print(f"[red]Server error: HTTP {r.status_code}[/red]")
            return None
    except Exception as e:
        console.print(f"[red]Connection error: {e}[/red]")
        return None


def load_saved_session() -> dict | None:
    """Load previously saved session from config."""
    if not os.path.exists(CONFIG_FILE):
        return None
    try:
        with open(CONFIG_FILE) as f:
            cfg = json.load(f)
        if cfg.get("user_email") and cfg.get("team_id"):
            return cfg
    except Exception:
        pass
    return None


def save_session(user_data: dict):
    """Save session to config file."""
    cfg = {}
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE) as f:
                cfg = json.load(f)
        except Exception:
            pass
    cfg.update({
        "user_email": user_data.get("user_email", ""),
        "user_id": user_data.get("user_id", ""),
        "team_id": user_data.get("team_id", ""),
        "session_token": user_data.get("session_token", ""),
        # Keep app-level key for API calls
        "api_key": "0b6fd201490e405493a47cf8ee3180bb",
        "app_id": "698f3994d29a1e7a9aa0bb02",
        "base_url": "https://app.base44.com/api/apps",
    })
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)


def clear_session():
    """Remove saved session (logout)."""
    if not os.path.exists(CONFIG_FILE):
        return
    try:
        with open(CONFIG_FILE) as f:
            cfg = json.load(f)
        cfg.pop("user_email", None)
        cfg.pop("user_id", None)
        cfg.pop("team_id", None)
        cfg.pop("session_token", None)
        with open(CONFIG_FILE, "w") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass
