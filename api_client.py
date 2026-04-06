"""
api_client.py
Handles all communication with the Stint Master website (Base44 backend).
Loads the race config schedule and can push session data back after a race.
"""

import json
import os
import requests
from typing import Optional, List, Dict, Any

# ── Config ────────────────────────────────────────────────────────────────────

CONFIG_FILE = os.path.join(os.path.dirname(__file__), "config.json")

DEFAULT_CONFIG = {
    "app_id": "698f3994d29a1e7a9aa0bb02",
    "api_key": "",          # Set via setup wizard
    "team_id": "",
    "base_url": "https://app.base44.com/api/apps"
}


def load_config() -> Dict:
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE) as f:
            return {**DEFAULT_CONFIG, **json.load(f)}
    return DEFAULT_CONFIG.copy()


def save_config(cfg: Dict):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)


# ── API Client ────────────────────────────────────────────────────────────────

class StintMasterClient:
    """
    Thin wrapper around the Base44 REST API for Stint Master.
    Uses an API key for authentication (no browser needed).
    """

    def __init__(self):
        self.cfg = load_config()
        self._session = requests.Session()
        self._session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
        })

    def _set_auth(self):
        api_key = self.cfg.get("api_key", "")
        if api_key:
            self._session.headers["api_key"] = api_key

    def _url(self, entity: str) -> str:
        app_id = self.cfg.get("app_id", "")
        base   = self.cfg.get("base_url", DEFAULT_CONFIG["base_url"])
        return f"{base}/{app_id}/entities/{entity}"

    def _update_url(self, entity: str, record_id: str) -> str:
        app_id = self.cfg.get("app_id", "")
        base   = self.cfg.get("base_url", DEFAULT_CONFIG["base_url"])
        return f"{base}/{app_id}/entities/{entity}/{record_id}"

    def test_connection(self) -> tuple[bool, str]:
        """Returns (success, message)."""
        self._set_auth()
        try:
            r = self._session.get(
                self._url("TeamMembership"),
                params={"limit": 1},
                timeout=10
            )
            if r.status_code == 200:
                return True, "Connected successfully"
            elif r.status_code == 401:
                return False, f"Invalid API key (401)"
            elif r.status_code == 403:
                return False, f"Access denied (403)"
            else:
                return False, f"HTTP {r.status_code}: {r.text[:200]}"
        except requests.RequestException as e:
            return False, str(e)

    def get_race_configs(self, team_id: str = "") -> List[Dict]:
        """Fetch all RaceConfig records for this team."""
        self._set_auth()
        params = {"limit": 100, "sort": "-created_date"}
        if team_id:
            params["team_id"] = team_id
        try:
            r = self._session.get(self._url("RaceConfig"), params=params, timeout=15)
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, list) else data.get("items", [])
        except Exception as e:
            print(f"[API] Failed to fetch configs: {e}")
            return []

    def get_team_events(self, team_id: str = "") -> List[Dict]:
        """Fetch TeamEvent records."""
        self._set_auth()
        params = {"limit": 50, "sort": "-date"}
        if team_id:
            params["team_id"] = team_id
        try:
            r = self._session.get(self._url("TeamEvent"), params=params, timeout=15)
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, list) else data.get("items", [])
        except Exception as e:
            print(f"[API] Failed to fetch events: {e}")
            return []

    def push_race_data(self, event_id: str, race_data: Dict) -> tuple[bool, str]:
        """
        Push parsed race_data to a TeamEvent record.
        This is the same format as the XML upload — works seamlessly.
        """
        self._set_auth()
        try:
            r = self._session.put(
                self._update_url("TeamEvent", event_id),
                json={"race_data": race_data},
                timeout=30
            )
            if r.status_code in (200, 204):
                return True, "Race data synced successfully"
            else:
                return False, f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as e:
            return False, str(e)

    def get_membership(self) -> Optional[Dict]:
        """Get the current user's team membership."""
        self._set_auth()
        try:
            r = self._session.get(
                self._url("TeamMembership"),
                params={"limit": 1},
                timeout=10
            )
            r.raise_for_status()
            data = r.json()
            items = data if isinstance(data, list) else data.get("items", [])
            return items[0] if items else None
        except Exception as e:
            print(f"[API] Failed to fetch membership: {e}")
            return None
