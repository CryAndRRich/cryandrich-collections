import hashlib
import sqlite3
import uuid
from datetime import datetime

from . import config, timeutil
from .auth import DeviceIdentity
from .db import transaction
from .errors import ApiError
from .schemas import CheckInRequest, TaskResultRequest
from .state_machine import (
    ACTIVE_STATUSES,
    DOWNLOAD_SLOT_STATUSES,
    IN_PROGRESS_STATUSES,
    STAGE_TO_STATUS,
    InvalidTransition,
    TaskStatus as S,
    is_duplicate,
    sql_in,
    validate_transition,
)

WAVE_DEADLINE_ERROR = "WAVE_DEADLINE_EXCEEDED"

_TASK_SELECT = """
SELECT t.*,
       tf.versionNo              AS toVersion,
       tf.checksum               AS toChecksum,
       tf.model                  AS toModel,
       tf.status                 AS toFirmwareStatus,
       tf.minRequiredVersionCode AS minRequiredVersionCode,
       ff.versionNo              AS fromVersion,
       c.status                  AS campaignStatus,
       c.maxConcurrentDevices    AS maxConcurrentDevices,
       w.status                  AS waveStatus,
       w.deadlineAt              AS waveDeadlineAt
  FROM device_tasks t
  JOIN firmware_versions tf ON tf.id = t.toFirmwareId
  LEFT JOIN firmware_versions ff ON ff.id = t.fromFirmwareId
  JOIN campaigns c ON c.id = t.campaignId
  JOIN campaign_waves w ON w.id = t.waveId
"""


def _resolve_firmware(conn: sqlite3.Connection, model: str, version: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, versionCode FROM firmware_versions WHERE model = ? AND versionNo = ?",
        (model, version),
    ).fetchone()


def load_task(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    return conn.execute(_TASK_SELECT + " WHERE t.id = ?", (task_id,)).fetchone()


def _load_active_task(conn: sqlite3.Connection, device_id: str) -> sqlite3.Row | None:
    return conn.execute(
        _TASK_SELECT + f" WHERE t.deviceId = ? AND t.status IN {sql_in(ACTIVE_STATUSES)}",
        (device_id,),
    ).fetchone()


def _update_task(conn: sqlite3.Connection, task: sqlite3.Row, now: datetime, **fields) -> None:
    fields.setdefault("lastHeartbeatAt", timeutil.to_iso(now))
    cols = ", ".join(f"{k} = ?" for k in fields)
    cur = conn.execute(
        f"UPDATE device_tasks SET {cols} WHERE id = ? AND status = ? AND attemptCount = ?",
        (*fields.values(), task["id"], task["status"], task["attemptCount"]),
    )
    if cur.rowcount != 1:
        raise ApiError(409, "Task vừa bị thay đổi bởi tiến trình khác, hãy thử lại",
                       {"reason": "CONCURRENT_MODIFICATION", "taskId": task["id"]})


def _set_device_firmware(conn: sqlite3.Connection, device_id: str, firmware_id: str,
                         partition: str) -> None:
    conn.execute("UPDATE devices SET currentFirmwareId = ?, activePartition = ? WHERE id = ?",
                 (firmware_id, partition, device_id))


def _retry_eligible_at(task: sqlite3.Row) -> str | None:
    attempt = task["attemptCount"]
    if attempt <= 1 or not task["lastHeartbeatAt"]:
        return None
    return timeutil.to_iso(timeutil.plus_seconds(
        timeutil.from_iso(task["lastHeartbeatAt"]), config.RETRY_BACKOFF_SECONDS[attempt - 2]))


def _outcome(status: S, attempt: int, next_eligible_at: str | None = None) -> dict:
    return {"status": status.value, "attempt": attempt, "nextEligibleAt": next_eligible_at}


def fail_or_retry(conn: sqlite3.Connection, task: sqlite3.Row, failure: S, now: datetime,
                  error_code: str | None, error_message: str | None) -> dict:
    validate_transition(S(task["status"]), failure)
    attempt = task["attemptCount"]
    if attempt < config.MAX_ATTEMPTS:
        _update_task(conn, task, now, status=S.PENDING.value, attemptCount=attempt + 1,
                     errorCode=error_code, errorMessage=error_message)
        next_at = timeutil.to_iso(
            timeutil.plus_seconds(now, config.RETRY_BACKOFF_SECONDS[attempt - 1]))
        return _outcome(S.PENDING, attempt + 1, next_at)

    _update_task(conn, task, now, status=failure.value, errorCode=error_code,
                 errorMessage=error_message, finishedAt=timeutil.to_iso(now))
    return _outcome(failure, attempt)


def expire_by_wave_deadline(conn: sqlite3.Connection, task: sqlite3.Row, now: datetime) -> None:
    validate_transition(S(task["status"]), S.TIMEOUT)
    _update_task(conn, task, now, status=S.TIMEOUT.value, errorCode=WAVE_DEADLINE_ERROR,
                 errorMessage="Wave đã quá hạn chót deadlineAt khi task chưa bắt đầu",
                 finishedAt=timeutil.to_iso(now))


def _finish_success(conn: sqlite3.Connection, task: sqlite3.Row, now: datetime,
                    partition: str) -> dict:
    validate_transition(S(task["status"]), S.SUCCESS)
    now_iso = timeutil.to_iso(now)
    _update_task(conn, task, now, status=S.SUCCESS.value, finishedAt=now_iso,
                 errorCode=None, errorMessage=None)
    _set_device_firmware(conn, task["deviceId"], task["toFirmwareId"], partition)
    conn.execute(
        "INSERT OR IGNORE INTO device_firmware_histories (id, deviceId, firmwareId, taskId, installedAt)"
        " VALUES (?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), task["deviceId"], task["toFirmwareId"], task["id"], now_iso),
    )
    return _outcome(S.SUCCESS, task["attemptCount"])


def _finish_rollback(conn: sqlite3.Connection, task: sqlite3.Row, now: datetime, model: str,
                     reported_version: str, partition: str,
                     error_code: str | None, error_message: str | None) -> dict:
    validate_transition(S(task["status"]), S.ROLLED_BACK)
    _update_task(conn, task, now, status=S.ROLLED_BACK.value, finishedAt=timeutil.to_iso(now),
                 errorCode=error_code or "ROLLED_BACK", errorMessage=error_message)
    fw = _resolve_firmware(conn, model, reported_version)
    _set_device_firmware(conn, task["deviceId"], fw["id"] if fw else task["fromFirmwareId"],
                         partition)
    return _outcome(S.ROLLED_BACK, task["attemptCount"])


def _presigned_url(task: sqlite3.Row, now: datetime) -> tuple[str, str]:
    expires = timeutil.plus_seconds(now, config.PRESIGNED_URL_TTL_SECONDS)
    exp_unix = int(expires.timestamp())
    sig = hashlib.sha256(f"{task['id']}:{task['attemptCount']}:{exp_unix}".encode()).hexdigest()[:16]
    url = (f"{config.FIRMWARE_CDN_BASE_URL}/{task['toModel']}/{task['toVersion']}.bin"
           f"?task={task['id']}&attempt={task['attemptCount']}&expires={exp_unix}&sig={sig}")
    return url, timeutil.to_iso(expires)


def _task_info(task: sqlite3.Row, now: datetime) -> dict:
    url, url_exp = _presigned_url(task, now)
    timeout = config.STATE_TIMEOUT_SECONDS.get(task["status"])
    deadline = None
    if timeout and task["lastHeartbeatAt"]:
        deadline = timeutil.to_iso(
            timeutil.plus_seconds(timeutil.from_iso(task["lastHeartbeatAt"]), timeout))
    return {
        "taskId": task["id"],
        "attempt": task["attemptCount"],
        "taskStatus": task["status"],
        "toVersion": task["toVersion"],
        "downloadUrl": url,
        "urlExpiresAt": url_exp,
        "checksum": task["toChecksum"],
        "stateDeadlineAt": deadline,
    }


def _checkin_response(now: datetime, task: dict | None = None) -> dict:
    return {"action": "UPDATE" if task else "NO_TASK", "task": task,
            "nextCheckInSeconds": config.CHECKIN_INTERVAL_SECONDS,
            "serverTime": timeutil.to_iso(now)}


def check_in(conn: sqlite3.Connection, device: DeviceIdentity, req: CheckInRequest,
             now: datetime) -> dict:
    if req.serialNo != device.serialNo:
        raise ApiError(403, "serialNo trong body không khớp với thiết bị đã ký request",
                       {"reason": "SERIAL_MISMATCH"})
    if req.model != device.model:
        raise ApiError(400, "model không khớp với dữ liệu đăng ký của thiết bị")

    with transaction(conn):
        now_iso = timeutil.to_iso(now)
        reported_fw = _resolve_firmware(conn, device.model, req.currentVersion)
        conn.execute(
            "UPDATE devices SET lastCheckInAt = ?, connectivity = 'ONLINE', activePartition = ?,"
            " currentFirmwareId = COALESCE(?, currentFirmwareId) WHERE id = ?",
            (now_iso, req.activePartition, reported_fw["id"] if reported_fw else None, device.id),
        )

        task = _load_active_task(conn, device.id)

        if task is None:
            late = conn.execute(
                _TASK_SELECT + " WHERE t.deviceId = ? AND t.status = ?"
                " ORDER BY t.finishedAt DESC LIMIT 1",
                (device.id, S.TIMEOUT.value),
            ).fetchone()
            if late is not None and late["toVersion"] == req.currentVersion:
                _finish_success(conn, late, now, req.activePartition)
            return _checkin_response(now)

        status = S(task["status"])
        if req.currentVersion == task["toVersion"]:
            _finish_success(conn, task, now, req.activePartition)
            return _checkin_response(now)
        if status == S.VERIFYING and req.currentVersion == task["fromVersion"]:
            _finish_rollback(conn, task, now, device.model, req.currentVersion,
                             req.activePartition, "ROLLBACK_DETECTED_ON_CHECKIN",
                             "Thiết bị check-in với firmware cũ khi task đang VERIFYING")
            return _checkin_response(now)

        if status in IN_PROGRESS_STATUSES:
            return _checkin_response(now, _task_info(task, now))

        if task["waveDeadlineAt"] and task["waveDeadlineAt"] < now_iso:
            expire_by_wave_deadline(conn, task, now)
            return _checkin_response(now)
        if task["campaignStatus"] != "RUNNING" or task["waveStatus"] != "RUNNING":
            return _checkin_response(now)
        eligible_at = _retry_eligible_at(task)
        if eligible_at and eligible_at > now_iso:
            return _checkin_response(now)
        if task["toFirmwareStatus"] != "APPROVED":
            return _checkin_response(now)

        min_code = task["minRequiredVersionCode"]
        if task["toModel"] != device.model or (min_code is not None and (
                reported_fw is None or reported_fw["versionCode"] < min_code)):
            _update_task(conn, task, now, status=S.FAILED.value, errorCode="INCOMPATIBLE",
                         errorMessage=f"Thiết bị {device.model} v{req.currentVersion} không đủ điều kiện"
                                      f" lên v{task['toVersion']} (yêu cầu versionCode >= {min_code})",
                         finishedAt=now_iso)
            return _checkin_response(now)

        slots_used = conn.execute(
            "SELECT COUNT(*) FROM device_tasks WHERE campaignId = ?"
            f" AND status IN {sql_in(DOWNLOAD_SLOT_STATUSES)}",
            (task["campaignId"],),
        ).fetchone()[0]
        if slots_used >= task["maxConcurrentDevices"]:
            return _checkin_response(now)

        _update_task(conn, task, now, status=S.DOWNLOADING.value,
                     startedAt=task["startedAt"] or now_iso)
        return _checkin_response(now, _task_info(load_task(conn, task["id"]), now))


def _result(task_id: str, outcome: dict, duplicate: bool) -> dict:
    return {"taskId": task_id, **outcome, "duplicate": duplicate}


def report_result(conn: sqlite3.Connection, device: DeviceIdentity, task_id: str,
                  req: TaskResultRequest, now: datetime) -> dict:
    with transaction(conn):
        task = load_task(conn, task_id)
        if task is None:
            raise ApiError(404, "Không tìm thấy task", {"taskId": task_id})
        if task["deviceId"] != device.id:
            raise ApiError(403, "Task không thuộc về thiết bị này",
                           {"reason": "TASK_NOT_OWNED", "taskId": task_id})

        current = S(task["status"])
        new = STAGE_TO_STATUS[req.stage]
        current_outcome = _outcome(current, task["attemptCount"],
                                   _retry_eligible_at(task) if current == S.PENDING else None)

        try:
            if new == S.SUCCESS:
                if req.reportedVersion != task["toVersion"]:
                    raise ApiError(409, "Báo SUCCESS nhưng phiên bản đang chạy không khớp firmware đích",
                                   {"reason": "VERSION_MISMATCH", "expected": task["toVersion"],
                                    "reported": req.reportedVersion})
                if current == S.SUCCESS:
                    return _result(task_id, current_outcome, duplicate=True)
                return _result(task_id, _finish_success(conn, task, now, req.activePartition), False)

            if req.attempt != task["attemptCount"]:
                if req.attempt < task["attemptCount"] and new == S.FAILED:
                    return _result(task_id, current_outcome, duplicate=True)
                raise ApiError(409, "Báo cáo thuộc lượt thử đã cũ",
                               {"reason": "STALE_ATTEMPT", "currentAttempt": task["attemptCount"],
                                "reportedAttempt": req.attempt})

            if is_duplicate(current, new):
                if current in IN_PROGRESS_STATUSES:
                    _update_task(conn, task, now)
                return _result(task_id, current_outcome, duplicate=True)

            if new == S.FAILED:
                outcome = fail_or_retry(conn, task, S.FAILED, now, req.errorCode or "UNKNOWN",
                                        req.errorMessage)
            elif new == S.ROLLED_BACK:
                outcome = _finish_rollback(conn, task, now, device.model, req.reportedVersion,
                                           req.activePartition, req.errorCode, req.errorMessage)
            else:
                validate_transition(current, new)
                _update_task(conn, task, now, status=new.value)
                outcome = _outcome(new, task["attemptCount"])
        except InvalidTransition as exc:
            raise ApiError(409, str(exc), {"reason": "INVALID_TRANSITION",
                                           "currentStatus": current.value})
        return _result(task_id, outcome, duplicate=False)
