import sqlite3
import uuid

import pytest
from conftest import task_row

from device_agent import config
from device_agent import seed as seed_mod

TARGET = seed_mod.TARGET_VERSION


def _start(dev):
    r = dev.check_in()
    assert r.status_code == 200
    return r.json()["data"]["task"]["taskId"]


def test_duplicate_progress_report_only_refreshes_heartbeat(devices, conn, clock):
    dev = devices[0]
    tid = _start(dev)
    first = dev.report(tid, "DOWNLOADED").json()
    before = dict(task_row(conn, tid))
    clock.advance(60)
    second = dev.report(tid, "DOWNLOADED")
    assert second.status_code == 200
    assert first["data"]["duplicate"] is False
    assert second.json()["message"] == "duplicate" and second.json()["data"]["duplicate"] is True
    after = dict(task_row(conn, tid))
    assert after["lastHeartbeatAt"] > before["lastHeartbeatAt"]
    before.pop("lastHeartbeatAt"), after.pop("lastHeartbeatAt")
    assert after == before


def test_duplicate_success_writes_history_once(devices, conn):
    dev = devices[0]
    tid = _start(dev)
    for _ in range(3):
        r = dev.report(tid, "SUCCESS", version=TARGET, partition="B")
        assert r.status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM device_firmware_histories WHERE taskId = ?",
                        (tid,)).fetchone()[0] == 1


def test_backward_transition_rejected(devices):
    dev = devices[0]
    tid = _start(dev)
    dev.report(tid, "VERIFYING")
    r = dev.report(tid, "DOWNLOADED")
    assert r.status_code == 409
    assert r.json()["data"]["reason"] == "INVALID_TRANSITION"


def test_conflicting_final_result_rejected(devices):
    dev = devices[0]
    tid = _start(dev)
    dev.report(tid, "VERIFYING")
    assert dev.report(tid, "ROLLED_BACK", error_code="ERR_WATCHDOG_BOOT_TIMEOUT").status_code == 200
    assert dev.report(tid, "SUCCESS", version=TARGET, partition="B").status_code == 409


def test_failed_schedules_retry_with_backoff(devices, conn, clock):
    dev = devices[0]
    tid = _start(dev)
    r = dev.report(tid, "FAILED", error_code="ERR_CHECKSUM_MISMATCH").json()["data"]
    assert (r["status"], r["attempt"]) == ("PENDING", 2)
    assert r["nextEligibleAt"] is not None

    dup = dev.report(tid, "FAILED", attempt=1, error_code="ERR_CHECKSUM_MISMATCH").json()["data"]
    assert dup["duplicate"] is True and task_row(conn, tid)["attemptCount"] == 2
    assert dup["nextEligibleAt"] == r["nextEligibleAt"]

    assert dev.check_in().json()["data"]["action"] == "NO_TASK"
    clock.advance(config.RETRY_BACKOFF_SECONDS[0] + 1)
    again = dev.check_in().json()["data"]
    assert again["action"] == "UPDATE" and again["task"]["attempt"] == 2


def test_retry_exhausted_becomes_final_failed(devices, conn, clock):
    dev = devices[0]
    tid = _start(dev)
    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        if attempt > 1:
            clock.advance(config.RETRY_BACKOFF_SECONDS[attempt - 2] + 1)
            assert dev.check_in().json()["data"]["task"]["attempt"] == attempt
        dev.report(tid, "FAILED", attempt=attempt, error_code="ERR_DOWNLOAD_INTERRUPTED")
    row = task_row(conn, tid)
    assert (row["status"], row["attemptCount"]) == ("FAILED", config.MAX_ATTEMPTS)
    assert row["finishedAt"] is not None


def test_stale_attempt_progress_rejected(devices, clock):
    dev = devices[0]
    tid = _start(dev)
    dev.report(tid, "FAILED", error_code="ERR_DOWNLOAD_INTERRUPTED")
    clock.advance(config.RETRY_BACKOFF_SECONDS[0] + 1)
    dev.check_in()
    r = dev.report(tid, "INSTALLING", attempt=1)
    assert r.status_code == 409
    assert r.json()["data"]["reason"] == "STALE_ATTEMPT"


def test_success_from_stale_attempt_accepted_when_version_matches(devices, conn, clock):
    from device_agent.sweeper import run_sweep
    dev = devices[0]
    tid = _start(dev)
    clock.advance(config.STATE_TIMEOUT_SECONDS["DOWNLOADING"] + 1)
    run_sweep(conn, clock.now())
    assert task_row(conn, tid)["attemptCount"] == 2
    r = dev.report(tid, "SUCCESS", attempt=1, version=TARGET, partition="B")
    assert r.status_code == 200 and task_row(conn, tid)["status"] == "SUCCESS"


def test_success_with_wrong_version_rejected(devices):
    dev = devices[0]
    tid = _start(dev)
    r = dev.report(tid, "SUCCESS", version=seed_mod.CURRENT_VERSION)
    assert r.status_code == 409 and r.json()["data"]["reason"] == "VERSION_MISMATCH"


def test_cannot_report_other_device_task(devices):
    tid = _start(devices[0])
    assert devices[1].report(tid, "INSTALLING").status_code == 403


def test_unknown_task_404(devices):
    assert devices[0].report(str(uuid.uuid4()), "INSTALLING").status_code == 404


def test_db_forbids_two_active_tasks_per_device(conn, seeded):
    existing = conn.execute("SELECT * FROM device_tasks LIMIT 1").fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO device_tasks (id, campaignId, waveId, deviceId, toFirmwareId, status)"
            " VALUES (?,?,?,?,?, 'PENDING')",
            (str(uuid.uuid4()), existing["campaignId"], existing["waveId"],
             existing["deviceId"], existing["toFirmwareId"]),
        )
