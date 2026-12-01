from conftest import task_row

from device_agent import config
from device_agent import seed as seed_mod
from device_agent.sweeper import run_sweep


def _start(dev):
    return dev.check_in().json()["data"]["task"]["taskId"]


def test_nothing_happens_before_deadline(devices, conn, clock):
    tid = _start(devices[0])
    clock.advance(config.STATE_TIMEOUT_SECONDS["DOWNLOADING"] - 1)
    assert run_sweep(conn, clock.now())["retried"] == 0
    assert task_row(conn, tid)["status"] == "DOWNLOADING"


def test_timeout_schedules_retry(devices, conn, clock):
    tid = _start(devices[0])
    clock.advance(config.STATE_TIMEOUT_SECONDS["DOWNLOADING"] + 1)
    assert run_sweep(conn, clock.now())["retried"] == 1
    row = task_row(conn, tid)
    assert (row["status"], row["attemptCount"], row["errorCode"]) == \
        ("PENDING", 2, "STATE_TIMEOUT_DOWNLOADING")


def test_timeout_uses_per_state_deadline(devices, conn, clock):
    dev = devices[0]
    tid = _start(dev)
    dev.report(tid, "VERIFYING")
    clock.advance(config.STATE_TIMEOUT_SECONDS["VERIFYING"] + 1)
    run_sweep(conn, clock.now())
    assert task_row(conn, tid)["errorCode"] == "STATE_TIMEOUT_VERIFYING"


def test_timeout_final_after_max_attempts_then_late_success_on_checkin(devices, conn, clock):
    dev = devices[0]
    tid = _start(dev)
    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        if attempt > 1:
            clock.advance(config.RETRY_BACKOFF_SECONDS[attempt - 2] + 1)
            dev.check_in()
        clock.advance(config.STATE_TIMEOUT_SECONDS["DOWNLOADING"] + 1)
        run_sweep(conn, clock.now())
    assert task_row(conn, tid)["status"] == "TIMEOUT"

    dev.check_in(version=seed_mod.TARGET_VERSION, partition="B")
    assert task_row(conn, tid)["status"] == "SUCCESS"


def test_silent_devices_marked_offline(devices, conn, clock):
    devices[0].check_in()
    clock.advance(config.CHECKIN_INTERVAL_SECONDS * config.OFFLINE_AFTER_MISSED_CHECKINS + 1)
    assert run_sweep(conn, clock.now())["markedOffline"] == 1


def test_wave_deadline_expires_pending_but_not_in_progress(devices, conn, clock):
    tid = _start(devices[0])
    devices[0].report(tid, "DOWNLOADED")
    now_iso = clock.now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    conn.execute("UPDATE campaign_waves SET status = 'RUNNING', deadlineAt = ?",
                 (now_iso,))
    clock.advance(60)
    result = run_sweep(conn, clock.now())
    assert result["waveDeadlineExpired"] == 9
    assert task_row(conn, tid)["status"] == "INSTALLING"
