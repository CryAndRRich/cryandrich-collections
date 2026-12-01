import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from device_agent import config, db, seed, timeutil
from device_agent.auth import signed_headers
from device_agent.main import app


class Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 23, 2, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(timeutil, "now", c.now)
    return c


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> str:
    path = str(tmp_path / "test.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    return path


@pytest.fixture
def conn(db_path):
    c = db.connect(db_path)
    yield c
    c.close()


@pytest.fixture
def seeded(conn, clock):
    return seed.seed(conn, devices=10, incompatible=1, open_all_waves=False, max_concurrent=3)


@pytest.fixture
def client(db_path):
    with TestClient(app) as c:
        yield c


class FakeDevice:
    def __init__(self, client: TestClient, serial: str, secret: str, version: str):
        self.client = client
        self.serial = serial
        self.secret = secret
        self.version = version
        self.partition = "A"

    def post(self, path: str, payload: dict, **header_overrides):
        body = json.dumps(payload).encode()
        headers = signed_headers(self.serial, self.secret, "POST", path, body)
        headers.update(header_overrides)
        return self.client.post(path, content=body, headers=headers)

    def check_in(self, version: str | None = None, partition: str | None = None):
        return self.post("/api/device-agent/check-in", {
            "serialNo": self.serial, "model": seed.MODEL,
            "currentVersion": version or self.version,
            "activePartition": partition or self.partition,
        })

    def report(self, task_id: str, stage: str, attempt: int = 1, version: str | None = None,
               partition: str | None = None, error_code: str | None = None):
        return self.post(f"/api/device-agent/tasks/{task_id}/result", {
            "attempt": attempt, "stage": stage,
            "reportedVersion": version or self.version,
            "activePartition": partition or self.partition,
            "errorCode": error_code,
        })


@pytest.fixture
def devices(client, seeded) -> list[FakeDevice]:
    return [FakeDevice(client, d["serialNo"], d["secret"], d["version"]) for d in seeded["devices"]]


def task_row(conn, task_id: str):
    return conn.execute("SELECT * FROM device_tasks WHERE id = ?", (task_id,)).fetchone()


def open_wave2(conn, seeded) -> None:
    conn.execute("UPDATE campaign_waves SET status = 'RUNNING' WHERE id = ?", (seeded["waveIds"][1],))
