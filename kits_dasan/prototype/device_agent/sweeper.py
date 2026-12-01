import sqlite3
from datetime import datetime

from . import config, timeutil
from .db import transaction
from .errors import ApiError
from .service import expire_by_wave_deadline, fail_or_retry, load_task
from .state_machine import IN_PROGRESS_STATUSES, TaskStatus as S, sql_in


def _timeout_silent_tasks(conn: sqlite3.Connection, now: datetime) -> tuple[int, int]:
    timed_out = retried = 0
    rows = conn.execute(
        f"SELECT id, status, lastHeartbeatAt FROM device_tasks WHERE status IN {sql_in(IN_PROGRESS_STATUSES)}"
    ).fetchall()
    for row in rows:
        deadline = timeutil.plus_seconds(timeutil.from_iso(row["lastHeartbeatAt"]),
                                         config.STATE_TIMEOUT_SECONDS[row["status"]])
        if deadline > now:
            continue
        try:
            outcome = fail_or_retry(
                conn, load_task(conn, row["id"]), S.TIMEOUT, now, f"STATE_TIMEOUT_{row['status']}",
                f"Không nhận được heartbeat sau khi ở trạng thái {row['status']} quá hạn",
            )
        except ApiError:
            continue
        if outcome["status"] == S.PENDING.value:
            retried += 1
        else:
            timed_out += 1
    return timed_out, retried


def _expire_overdue_waves(conn: sqlite3.Connection, now: datetime) -> int:
    rows = conn.execute(
        "SELECT t.id FROM device_tasks t JOIN campaign_waves w ON w.id = t.waveId"
        " WHERE t.status = ? AND w.deadlineAt IS NOT NULL AND w.deadlineAt < ?",
        (S.PENDING.value, timeutil.to_iso(now)),
    ).fetchall()
    for row in rows:
        expire_by_wave_deadline(conn, load_task(conn, row["id"]), now)
    return len(rows)


def _mark_offline(conn: sqlite3.Connection, now: datetime) -> int:
    offline_before = timeutil.to_iso(timeutil.plus_seconds(
        now, -config.CHECKIN_INTERVAL_SECONDS * config.OFFLINE_AFTER_MISSED_CHECKINS))
    return conn.execute(
        "UPDATE devices SET connectivity = 'OFFLINE' WHERE connectivity = 'ONLINE' AND lastCheckInAt < ?",
        (offline_before,),
    ).rowcount


def run_sweep(conn: sqlite3.Connection, now: datetime) -> dict:
    with transaction(conn):
        timed_out, retried = _timeout_silent_tasks(conn, now)
        wave_expired = _expire_overdue_waves(conn, now)
        offline = _mark_offline(conn, now)
    return {"retried": retried, "timedOut": timed_out, "waveDeadlineExpired": wave_expired,
            "markedOffline": offline}
