"""Alert state change detector, SQLite persistence, and async webhook dispatcher."""

from __future__ import annotations
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
import httpx
DEFAULT_DB_PATH = Path(os.getenv("METRICS_DB_PATH", "metrics.db"))

def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(1.0, min(100.0, float(raw)))
    except ValueError:
        return default

class AlertManager:
    """Persists metrics & alerts in SQLite and dispatches state-transition webhooks."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._cpu_high = False
        self._ram_high = False
        self._container_states: dict[str, str] = {}
        self._down_containers: set[str] = set()
        self._init_db()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS metrics_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    cpu_percent REAL NOT NULL,
                    ram_percent REAL NOT NULL,
                    ram_used_gb REAL NOT NULL,
                    ram_total_gb REAL NOT NULL,
                    disk_percent REAL NOT NULL,
                    disk_used_gb REAL NOT NULL,
                    disk_total_gb REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_metrics_timestamp
                    ON metrics_history(timestamp);

                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    source TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    webhook_sent INTEGER NOT NULL DEFAULT 0,
                    webhook_status TEXT NOT NULL DEFAULT 'skipped'
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS updates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    from_commit TEXT NOT NULL,
                    to_commit TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    duration_seconds REAL
                );
                CREATE INDEX IF NOT EXISTS idx_updates_timestamp
                    ON updates(timestamp DESC);
                """
            )

            defaults = {
                "alert_webhook_url": os.getenv("ALERT_WEBHOOK_URL", "").strip(),
                "cpu_threshold": str(_env_float("CPU_THRESHOLD", 90.0)),
                "ram_threshold": str(_env_float("RAM_THRESHOLD", 90.0)),
                "poll_interval": str(max(1.0, min(60.0, float(os.getenv("POLL_INTERVAL", "2.0"))))),
            }
            for key, value in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

    def get_settings(self) -> dict[str, Any]:
        with self._db() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        data = {row["key"]: row["value"] for row in rows}
        return {
            "alert_webhook_url": data.get("alert_webhook_url", ""),
            "cpu_threshold": float(data.get("cpu_threshold", 90.0)),
            "ram_threshold": float(data.get("ram_threshold", 90.0)),
            "poll_interval": float(data.get("poll_interval", 2.0)),
        }

    def update_settings(
        self,
        *,
        alert_webhook_url: str | None = None,
        cpu_threshold: float | None = None,
        ram_threshold: float | None = None,
        poll_interval: float | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, str] = {}
        if alert_webhook_url is not None:
            updates["alert_webhook_url"] = alert_webhook_url.strip()
        if cpu_threshold is not None:
            updates["cpu_threshold"] = str(round(max(1.0, min(100.0, cpu_threshold)), 1))
        if ram_threshold is not None:
            updates["ram_threshold"] = str(round(max(1.0, min(100.0, ram_threshold)), 1))
        if poll_interval is not None:
            updates["poll_interval"] = str(round(max(1.0, min(60.0, poll_interval)), 1))

        if updates:
            with self._db() as conn:
                for key, value in updates.items():
                    conn.execute(
                        """
                        INSERT INTO settings (key, value) VALUES (?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value
                        """,
                        (key, value),
                    )
        return self.get_settings()

    def record_metrics(self, metrics: dict[str, Any]) -> None:
        """Store a metric sample and prune records older than 24 hours."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with self._db() as conn:
            conn.execute(
                """
                INSERT INTO metrics_history (
                    timestamp, cpu_percent, ram_percent, ram_used_gb,
                    ram_total_gb, disk_percent, disk_used_gb, disk_total_gb
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    metrics["timestamp"],
                    metrics["cpu"]["percent"],
                    metrics["ram"]["percent"],
                    metrics["ram"]["used_gb"],
                    metrics["ram"]["total_gb"],
                    metrics["disk"]["percent"],
                    metrics["disk"]["used_gb"],
                    metrics["disk"]["total_gb"],
                ),
            )
            conn.execute("DELETE FROM metrics_history WHERE timestamp < ?", (cutoff,))

    def get_metrics_history(self, minutes: int = 5) -> list[dict[str, Any]]:
        """Return metric readings from the last N minutes ordered oldest-first."""
        since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
        with self._db() as conn:
            rows = conn.execute(
                """
                SELECT timestamp, cpu_percent, ram_percent, ram_used_gb,
                       ram_total_gb, disk_percent
                FROM metrics_history
                WHERE timestamp >= ?
                ORDER BY timestamp ASC
                """,
                (since,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, severity, source, event_type,
                       message, webhook_sent, webhook_status
                FROM alert_history
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def clear_alerts(self) -> None:
        with self._db() as conn:
            conn.execute("DELETE FROM alert_history")

    def _insert_alert(
        self,
        *,
        timestamp: str,
        severity: str,
        source: str,
        event_type: str,
        message: str,
        webhook_sent: bool,
        webhook_status: str,
    ) -> dict[str, Any]:
        with self._db() as conn:
            cur = conn.execute(
                """
                INSERT INTO alert_history (
                    timestamp, severity, source, event_type,
                    message, webhook_sent, webhook_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp,
                    severity,
                    source,
                    event_type,
                    message,
                    1 if webhook_sent else 0,
                    webhook_status,
                ),
            )
            alert_id = cur.lastrowid
        return {
            "id": alert_id,
            "timestamp": timestamp,
            "severity": severity,
            "source": source,
            "event_type": event_type,
            "message": message,
            "webhook_sent": 1 if webhook_sent else 0,
            "webhook_status": webhook_status,
        }

    async def _send_webhook(
        self, webhook_url: str, event: dict[str, str]
    ) -> tuple[bool, str]:
        """Dispatch an async JSON webhook tailored for Discord, Telegram, or generic endpoints."""
        if not webhook_url:
            return False, "no webhook configured"

        parsed = urlparse(webhook_url)
        host = (parsed.netloc or "").lower()
        title = f"H Docker [{event['severity'].upper()}] - {event['source']}"
        text = f"{title}\n{event['message']}\nTime: {event['timestamp']}"

        if "discord.com" in host or "discordapp.com" in host:
            color_map = {
                "critical": 0xEF4444,
                "warning": 0xF59E0B,
                "recovery": 0x10B981,
                "info": 0x38BDF8,
            }
            payload: dict[str, Any] = {
                "username": "H Docker",
                "embeds": [
                    {
                        "title": title,
                        "description": event["message"],
                        "color": color_map.get(event["severity"], 0x38BDF8),
                        "timestamp": event["timestamp"],
                        "footer": {"text": f"Event: {event['event_type']}"},
                    }
                ],
            }
        elif "api.telegram.org" in host:
            payload = {"text": text}
            qs = parse_qs(parsed.query)
            if "chat_id" in qs and qs["chat_id"]:
                payload["chat_id"] = qs["chat_id"][0]
        else:
            payload = {
                "app": "H Docker",
                "timestamp": event["timestamp"],
                "severity": event["severity"],
                "source": event["source"],
                "event_type": event["event_type"],
                "message": event["message"],
            }

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.post(webhook_url, json=payload)
            if 200 <= response.status_code < 300:
                return True, f"HTTP {response.status_code}"
            return False, f"HTTP {response.status_code}"
        except httpx.HTTPError as exc:
            return False, f"error: {type(exc).__name__}"

    async def trigger_custom_alert(
        self,
        *,
        severity: str,
        source: str,
        event_type: str,
        message: str,
    ) -> dict[str, Any]:
        """Manually log and dispatch an alert (used for webhook testing)."""
        settings = self.get_settings()
        timestamp = datetime.now(timezone.utc).isoformat()
        event = {
            "timestamp": timestamp,
            "severity": severity,
            "source": source,
            "event_type": event_type,
            "message": message,
        }
        sent, status = await self._send_webhook(settings["alert_webhook_url"], event)
        return self._insert_alert(
            timestamp=timestamp,
            severity=severity,
            source=source,
            event_type=event_type,
            message=message,
            webhook_sent=sent,
            webhook_status=status,
        )

    async def evaluate(
        self, metrics: dict[str, Any], docker_data: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Detect threshold and container state transitions, log them, and send webhooks."""
        settings = self.get_settings()
        cpu_thresh = settings["cpu_threshold"]
        ram_thresh = settings["ram_threshold"]
        webhook_url = settings["alert_webhook_url"]
        now_iso = metrics["timestamp"]

        pending_events: list[dict[str, str]] = []

        cpu_pct = metrics["cpu"]["percent"]
        if not self._cpu_high and cpu_pct >= cpu_thresh:
            self._cpu_high = True
            pending_events.append(
                {
                    "timestamp": now_iso,
                    "severity": "critical",
                    "source": "cpu",
                    "event_type": "threshold_exceeded",
                    "message": f"CPU usage reached {cpu_pct:.1f}% (threshold: {cpu_thresh:.0f}%).",
                }
            )
        elif self._cpu_high and cpu_pct < cpu_thresh:
            self._cpu_high = False
            pending_events.append(
                {
                    "timestamp": now_iso,
                    "severity": "recovery",
                    "source": "cpu",
                    "event_type": "threshold_recovered",
                    "message": f"CPU usage recovered to {cpu_pct:.1f}% (below {cpu_thresh:.0f}%).",
                }
            )
        ram_pct = metrics["ram"]["percent"]
        if not self._ram_high and ram_pct >= ram_thresh:
            self._ram_high = True
            pending_events.append(
                {
                    "timestamp": now_iso,
                    "severity": "critical",
                    "source": "ram",
                    "event_type": "threshold_exceeded",
                    "message": f"RAM usage reached {ram_pct:.1f}% (threshold: {ram_thresh:.0f}%).",
                }
            )
        elif self._ram_high and ram_pct < ram_thresh:
            self._ram_high = False
            pending_events.append(
                {
                    "timestamp": now_iso,
                    "severity": "recovery",
                    "source": "ram",
                    "event_type": "threshold_recovered",
                    "message": f"RAM usage recovered to {ram_pct:.1f}% (below {ram_thresh:.0f}%).",
                }
            )
        if docker_data.get("available"):
            current_states: dict[str, str] = {}
            for container in docker_data.get("containers", []):
                name = container["name"]
                status = container["status"]
                current_states[name] = status

                prev_status = self._container_states.get(name)
                if prev_status in ("running", "restarting") and status in (
                    "exited",
                    "dead",
                ):
                    self._down_containers.add(name)
                    pending_events.append(
                        {
                            "timestamp": now_iso,
                            "severity": "critical",
                            "source": f"container:{name}",
                            "event_type": "container_down",
                            "message": f"Container '{name}' transitioned from {prev_status} to {status}.",
                        }
                    )
                elif name in self._down_containers and status == "running":
                    self._down_containers.discard(name)
                    pending_events.append(
                        {
                            "timestamp": now_iso,
                            "severity": "recovery",
                            "source": f"container:{name}",
                            "event_type": "container_recovered",
                            "message": f"Container '{name}' is back up and running.",
                        }
                    )
            self._container_states = current_states
        created_alerts: list[dict[str, Any]] = []
        for event in pending_events:
            sent, status = await self._send_webhook(webhook_url, event)
            created_alerts.append(
                self._insert_alert(
                    timestamp=event["timestamp"],
                    severity=event["severity"],
                    source=event["source"],
                    event_type=event["event_type"],
                    message=event["message"],
                    webhook_sent=sent,
                    webhook_status=status,
                )
            )
        return created_alerts