"""FastAPI server for H Docker — Hardware & Docker Status Dashboard."""

from __future__ import annotations
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncGenerator
from dotenv import load_dotenv
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from backend.alerts import AlertManager
from backend.docker_monitor import DockerMonitor
from backend.metrics import collect_system_metrics
from backend.updater import UpdateManager

load_dotenv()
BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_INDEX = BASE_DIR / "frontend" / "index.html"
POLL_INTERVAL_SECONDS = 2.0

class SettingsUpdate(BaseModel):
    alert_webhook_url: str | None = None
    cpu_threshold: float | None = Field(default=None, ge=1.0, le=100.0)
    ram_threshold: float | None = Field(default=None, ge=1.0, le=100.0)
    poll_interval: float | None = Field(default=None, ge=1.0, le=60.0)

class MonitorService:
    """Coordinates periodic sampling, SQLite logging, alerts, and SSE fan-out."""

    def __init__(self) -> None:
        self.docker = DockerMonitor()
        self.alerts = AlertManager()
        self.subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self.latest_snapshot: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None

    async def sample_once(self) -> dict[str, Any]:
        """Collect system + Docker metrics, record to SQLite, and evaluate alerts."""
        system_metrics = collect_system_metrics()
        docker_data = await asyncio.to_thread(self.docker.collect)

        self.alerts.record_metrics(system_metrics)
        new_alerts = await self.alerts.evaluate(system_metrics, docker_data)

        snapshot = {
            "system": system_metrics,
            "docker": docker_data,
            "settings": self.alerts.get_settings(),
            "alerts": self.alerts.get_alerts(limit=50),
            "new_alerts": new_alerts,
        }
        self.latest_snapshot = snapshot
        return snapshot

    async def _loop(self) -> None:
        while True:
            try:
                snapshot = await self.sample_once()
                for queue in list(self.subscribers):
                    if queue.full():
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    await queue.put(snapshot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[H Docker] Collector loop error: {exc}")
            
            # Get current poll interval from settings
            settings = self.alerts.get_settings()
            poll_interval = settings.get("poll_interval", POLL_INTERVAL_SECONDS)
            await asyncio.sleep(poll_interval)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

monitor = MonitorService()
updater = UpdateManager()

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    await monitor.sample_once()
    monitor.start()
    try:
        yield
    finally:
        await monitor.stop()

app = FastAPI(
    title="H Docker",
    description="Lightweight, self-hosted hardware & Docker monitoring with real-time alerts.",
    version="1.0.0",
    lifespan=lifespan,
)

@app.get("/", include_in_schema=False)
async def serve_dashboard() -> FileResponse:
    return FileResponse(FRONTEND_INDEX)


@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon() -> FileResponse:
    """Serve the favicon.ico file."""
    favicon_path = BASE_DIR / "frontend" / "favicon.ico"
    if favicon_path.exists():
        return FileResponse(favicon_path)
    # Return a simple SVG favicon if file doesn't exist
    from fastapi.responses import Response
    svg_icon = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <rect x="3" y="4" width="7" height="6" rx="1" fill="#22d3ee"/>
        <rect x="14" y="4" width="7" height="6" rx="1" fill="#22d3ee"/>
        <rect x="3" y="14" width="7" height="6" rx="1" fill="#22d3ee"/>
        <path d="M14 17h7M17.5 13.5v7" stroke="#22d3ee"/>
    </svg>'''
    return Response(content=svg_icon, media_type="image/svg+xml")

@app.get("/api/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "H Docker"}

@app.get("/api/snapshot")
async def get_snapshot() -> dict[str, Any]:
    if monitor.latest_snapshot is None:
        return await monitor.sample_once()
    return monitor.latest_snapshot

@app.get("/api/history")
async def get_history(minutes: int = Query(default=5, ge=1, le=1440)) -> dict[str, Any]:
    return {"minutes": minutes, "points": monitor.alerts.get_metrics_history(minutes)}

@app.get("/api/alerts")
async def get_alerts(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    return {"alerts": monitor.alerts.get_alerts(limit=limit)}

@app.delete("/api/alerts")
async def clear_alerts() -> dict[str, str]:
    monitor.alerts.clear_alerts()
    if monitor.latest_snapshot is not None:
        monitor.latest_snapshot["alerts"] = []
    return {"status": "cleared"}

@app.post("/api/alerts/test")
async def send_test_alert() -> dict[str, Any]:
    alert = await monitor.alerts.trigger_custom_alert(
        severity="info",
        source="system",
        event_type="test_alert",
        message="Test notification triggered from H Docker dashboard.",
    )
    return {"alert": alert}

@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return monitor.alerts.get_settings()

@app.post("/api/settings")
async def update_settings(payload: SettingsUpdate) -> dict[str, Any]:
    updated = monitor.alerts.update_settings(
        alert_webhook_url=payload.alert_webhook_url,
        cpu_threshold=payload.cpu_threshold,
        ram_threshold=payload.ram_threshold,
        poll_interval=payload.poll_interval,
    )
    if monitor.latest_snapshot is not None:
        monitor.latest_snapshot["settings"] = updated
    return updated

@app.get("/api/stream")
async def stream_metrics() -> StreamingResponse:
    """Server-Sent Events endpoint pushing system & container metrics every 2 seconds."""
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=4)
    monitor.subscribers.add(queue)

    async def event_generator() -> AsyncGenerator[str, None]:
        try:
            initial = monitor.latest_snapshot or await monitor.sample_once()
            yield f"data: {json.dumps(initial)}\n\n"
            while True:
                payload = await queue.get()
                yield f"data: {json.dumps(payload)}\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            monitor.subscribers.discard(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

@app.get("/api/update/check")
async def check_update() -> dict[str, Any]:
    """Check if updates are available from git remote."""
    return await updater.check_for_updates()

@app.get("/api/update/status")
async def get_update_status() -> dict[str, Any]:
    """Get current update operation status."""
    return updater.get_status()

@app.post("/api/update/install")
async def install_update() -> dict[str, Any]:
    """Trigger update installation and restart."""
    return await updater.install_update()

@app.post("/api/update/reset")
async def reset_update() -> dict[str, str]:
    """Reset update status to idle."""
    updater.reset()
    return {"status": "reset"}