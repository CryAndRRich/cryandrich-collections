import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from . import config, timeutil
from .db import get_db
from .state_machine import (
    DOWNLOAD_SLOT_STATUSES,
    IN_PROGRESS_STATUSES,
    TERMINAL_STATUSES,
    TaskStatus as S,
    sql_in,
)

router = APIRouter(include_in_schema=False)

_HTML_PATH = Path(__file__).parent / "static" / "dashboard.html"


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard_page() -> HTMLResponse:
    return HTMLResponse(_HTML_PATH.read_text(encoding="utf-8"))


def _elapsed_seconds(conn: sqlite3.Connection, campaign_id: str, running: bool) -> float | None:
    first_start, last_event = conn.execute(
        "SELECT MIN(startedAt), MAX(COALESCE(finishedAt, lastHeartbeatAt)) FROM device_tasks"
        " WHERE campaignId = ?", (campaign_id,)).fetchone()
    if not first_start:
        return None
    end = timeutil.now() if running or not last_event else timeutil.from_iso(last_event)
    return max(0.0, (end - timeutil.from_iso(first_start)).total_seconds())


@router.get("/api/dashboard/state")
def dashboard_state(conn: sqlite3.Connection = Depends(get_db)) -> dict:
    campaign = conn.execute(
        "SELECT c.id, c.name, c.status, c.maxConcurrentDevices, c.failureThresholdPercent,"
        " f.versionNo AS targetVersion FROM campaigns c"
        " JOIN firmware_versions f ON f.id = c.firmwareId"
        " ORDER BY c.startedAt DESC LIMIT 1").fetchone()
    if campaign is None:
        return {"campaign": None, "waves": [], "devices": [], "counts": {},
                "timeScale": config.TIME_SCALE}

    waves = [dict(r) for r in conn.execute(
        "SELECT w.waveOrder, w.rolloutPercentage, w.status, COUNT(t.id) AS total,"
        f" SUM(CASE WHEN t.status IN {sql_in(TERMINAL_STATUSES)} THEN 1 ELSE 0 END) AS done"
        " FROM campaign_waves w LEFT JOIN device_tasks t ON t.waveId = w.id"
        " WHERE w.campaignId = ? GROUP BY w.id ORDER BY w.waveOrder",
        (campaign["id"],))]

    devices = [dict(r) for r in conn.execute(
        "SELECT d.serialNo, d.connectivity, d.activePartition, f.versionNo AS currentVersion,"
        " t.status, t.attemptCount, t.errorCode, w.waveOrder"
        " FROM devices d"
        " JOIN device_tasks t ON t.id = (SELECT id FROM device_tasks"
        "     WHERE deviceId = d.id AND campaignId = ? ORDER BY rowid DESC LIMIT 1)"
        " JOIN campaign_waves w ON w.id = t.waveId"
        " LEFT JOIN firmware_versions f ON f.id = d.currentFirmwareId"
        " ORDER BY d.serialNo", (campaign["id"],))]

    counts = dict(conn.execute(
        "SELECT status, COUNT(*) FROM device_tasks WHERE campaignId = ? GROUP BY status",
        (campaign["id"],)).fetchall())

    in_flight = sum(counts.get(s.value, 0) for s in IN_PROGRESS_STATUSES)
    any_online = any(d["connectivity"] == "ONLINE" for d in devices)
    running = in_flight > 0 or (counts.get(S.PENDING.value, 0) > 0 and any_online)

    info = dict(campaign)
    info.pop("id")
    return {
        "campaign": info,
        "elapsedSeconds": _elapsed_seconds(conn, campaign["id"], running),
        "running": running,
        "waves": waves,
        "devices": devices,
        "counts": counts,
        "slotsUsed": sum(counts.get(s.value, 0) for s in DOWNLOAD_SLOT_STATUSES),
        "retries": sum(max(0, d["attemptCount"] - 1) for d in devices),
        "timeScale": config.TIME_SCALE,
    }
