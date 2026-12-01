from conftest import open_wave2, task_row

from device_agent import config
from device_agent import seed as seed_mod


def _data(resp):
    assert resp.status_code == 200, resp.json()
    return resp.json()["data"]


def test_wave1_device_receives_task(devices, conn):
    data = _data(devices[0].check_in())
    assert data["action"] == "UPDATE"
    task = data["task"]
    assert task["attempt"] == 1
    assert task["taskStatus"] == "DOWNLOADING"
    assert task["toVersion"] == seed_mod.TARGET_VERSION
    assert f"/{seed_mod.TARGET_VERSION}.bin?" in task["downloadUrl"]
    assert task["stateDeadlineAt"] is not None
    assert data["nextCheckInSeconds"] == 300
    device = conn.execute("SELECT * FROM devices WHERE serialNo = ?", (devices[0].serial,)).fetchone()
    assert device["connectivity"] == "ONLINE" and device["lastCheckInAt"] is not None


def test_wave2_device_waits_until_wave_opens(devices, conn, seeded):
    assert _data(devices[1].check_in())["action"] == "NO_TASK"
    open_wave2(conn, seeded)
    assert _data(devices[1].check_in())["action"] == "UPDATE"


def test_repeated_checkin_returns_same_task(devices, conn):
    first = _data(devices[0].check_in())["task"]
    second = _data(devices[0].check_in())["task"]
    assert (first["taskId"], first["attempt"]) == (second["taskId"], second["attempt"])
    active = conn.execute(
        "SELECT COUNT(*) FROM device_tasks t JOIN devices d ON d.id = t.deviceId"
        " WHERE d.serialNo = ? AND t.status IN ('PENDING','DOWNLOADING','INSTALLING','VERIFYING')",
        (devices[0].serial,),
    ).fetchone()[0]
    assert active == 1


def test_max_concurrent_devices_limit(devices, conn, seeded):
    open_wave2(conn, seeded)
    actions = [_data(d.check_in())["action"] for d in devices[:4]]
    assert actions == ["UPDATE", "UPDATE", "UPDATE", "NO_TASK"]
    t = _data(devices[0].check_in())["task"]
    assert _data(devices[0].report(t["taskId"], "DOWNLOADED"))["status"] == "INSTALLING"
    assert _data(devices[3].check_in())["action"] == "UPDATE"


def test_download_failure_releases_slot(devices, conn, seeded):
    open_wave2(conn, seeded)
    tasks = [_data(d.check_in())["task"] for d in devices[:3]]
    assert _data(devices[3].check_in())["action"] == "NO_TASK"
    devices[0].report(tasks[0]["taskId"], "FAILED", error_code="ERR_DOWNLOAD_INTERRUPTED")
    assert _data(devices[3].check_in())["action"] == "UPDATE"


def test_wave_deadline_expires_pending_task(devices, conn, clock):
    clock.advance(config.DEFAULT_WAVE_DEADLINE_SECONDS + 1)
    assert _data(devices[0].check_in())["action"] == "NO_TASK"
    row = conn.execute(
        "SELECT t.status, t.errorCode FROM device_tasks t JOIN devices d ON d.id = t.deviceId"
        " WHERE d.serialNo = ?", (devices[0].serial,)).fetchone()
    assert (row["status"], row["errorCode"]) == ("TIMEOUT", "WAVE_DEADLINE_EXCEEDED")


def test_paused_campaign_gives_no_new_task(devices, conn, seeded):
    conn.execute("UPDATE campaigns SET status = 'PAUSED' WHERE id = ?", (seeded["campaignId"],))
    assert _data(devices[0].check_in())["action"] == "NO_TASK"


def test_paused_campaign_does_not_interrupt_in_progress_device(devices, conn, seeded):
    task = _data(devices[0].check_in())["task"]
    conn.execute("UPDATE campaigns SET status = 'PAUSED' WHERE id = ?", (seeded["campaignId"],))
    again = _data(devices[0].check_in())
    assert again["action"] == "UPDATE" and again["task"]["taskId"] == task["taskId"]


def test_never_dispatch_deprecated_firmware(devices, conn, seeded):
    conn.execute("UPDATE firmware_versions SET status = 'DEPRECATED' WHERE id = ?",
                 (seeded["firmware"][seed_mod.TARGET_VERSION],))
    assert _data(devices[0].check_in())["action"] == "NO_TASK"


def test_incompatible_device_task_failed(devices, conn, seeded):
    open_wave2(conn, seeded)
    old = devices[-1]
    assert _data(old.check_in())["action"] == "NO_TASK"
    row = conn.execute(
        "SELECT t.status, t.errorCode FROM device_tasks t JOIN devices d ON d.id = t.deviceId"
        " WHERE d.serialNo = ?", (old.serial,)).fetchone()
    assert (row["status"], row["errorCode"]) == ("FAILED", "INCOMPATIBLE")


def test_full_happy_path_updates_device_and_history(devices, conn, seeded):
    dev = devices[0]
    tid = _data(dev.check_in())["task"]["taskId"]
    assert _data(dev.report(tid, "DOWNLOADED"))["status"] == "INSTALLING"
    assert _data(dev.report(tid, "INSTALLING"))["duplicate"] is True
    assert _data(dev.report(tid, "VERIFYING"))["status"] == "VERIFYING"
    done = _data(dev.report(tid, "SUCCESS", version=seed_mod.TARGET_VERSION, partition="B"))
    assert done["status"] == "SUCCESS"
    device = conn.execute("SELECT * FROM devices WHERE serialNo = ?", (dev.serial,)).fetchone()
    assert device["currentFirmwareId"] == seeded["firmware"][seed_mod.TARGET_VERSION]
    assert device["activePartition"] == "B"
    assert conn.execute("SELECT COUNT(*) FROM device_firmware_histories WHERE taskId = ?",
                        (tid,)).fetchone()[0] == 1
    assert task_row(conn, tid)["finishedAt"] is not None


def test_checkin_with_old_version_while_verifying_means_rollback(devices, conn):
    dev = devices[0]
    tid = _data(dev.check_in())["task"]["taskId"]
    dev.report(tid, "VERIFYING")
    assert _data(dev.check_in(version=seed_mod.CURRENT_VERSION, partition="A"))["action"] == "NO_TASK"
    row = task_row(conn, tid)
    assert (row["status"], row["errorCode"]) == ("ROLLED_BACK", "ROLLBACK_DETECTED_ON_CHECKIN")


def test_checkin_with_target_version_reconciles_success(devices, conn):
    dev = devices[0]
    tid = _data(dev.check_in())["task"]["taskId"]
    dev.report(tid, "VERIFYING")
    assert _data(dev.check_in(version=seed_mod.TARGET_VERSION, partition="B"))["action"] == "NO_TASK"
    assert task_row(conn, tid)["status"] == "SUCCESS"


def test_serial_in_body_must_match_signer(devices):
    dev = devices[0]
    r = dev.post("/api/device-agent/check-in", {
        "serialNo": devices[1].serial, "model": seed_mod.MODEL,
        "currentVersion": dev.version, "activePartition": "A"})
    assert r.status_code == 403
