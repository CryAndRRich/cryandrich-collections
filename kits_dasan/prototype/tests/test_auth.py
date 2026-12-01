import json

from device_agent.auth import signed_headers

PATH = "/api/device-agent/check-in"


def _payload(dev):
    return {"serialNo": dev.serial, "model": "DASAN-H660GM",
            "currentVersion": dev.version, "activePartition": "A"}


def test_valid_signature_ok(devices):
    assert devices[0].check_in().status_code == 200


def test_missing_headers_401(client, devices):
    r = client.post(PATH, json=_payload(devices[0]))
    assert r.status_code == 401
    assert r.json() == {"status": 401, "message": "Xác thực thiết bị thất bại",
                        "data": {"reason": "MISSING_AUTH_HEADERS"}}


def test_wrong_secret_401(client, devices):
    dev = devices[0]
    body = json.dumps(_payload(dev)).encode()
    headers = signed_headers(dev.serial, "wrong-secret", "POST", PATH, body)
    r = client.post(PATH, content=body, headers=headers)
    assert r.status_code == 401
    assert r.json()["data"]["reason"] == "INVALID_SIGNATURE"


def test_tampered_body_401(client, devices):
    dev = devices[0]
    body = json.dumps(_payload(dev)).encode()
    headers = signed_headers(dev.serial, dev.secret, "POST", PATH, body)
    tampered = body.replace(b"2.3.0", b"9.9.9")
    assert client.post(PATH, content=tampered, headers=headers).status_code == 401


def test_replayed_old_request_401(client, devices, clock):
    dev = devices[0]
    body = json.dumps(_payload(dev)).encode()
    old_ts = int(clock.now().timestamp()) - 301
    headers = signed_headers(dev.serial, dev.secret, "POST", PATH, body, timestamp=old_ts)
    r = client.post(PATH, content=body, headers=headers)
    assert r.status_code == 401
    assert r.json()["data"]["reason"] == "TIMESTAMP_OUT_OF_WINDOW"


def test_unknown_serial_401_not_404(client, devices):
    body = json.dumps({**_payload(devices[0]), "serialNo": "DSN-FAKE"}).encode()
    headers = signed_headers("DSN-FAKE", "x", "POST", PATH, body)
    assert client.post(PATH, content=body, headers=headers).status_code == 401


def test_signature_bound_to_path(client, devices):
    dev = devices[0]
    body = json.dumps(_payload(dev)).encode()
    headers = signed_headers(dev.serial, dev.secret, "POST", PATH, body)
    r = client.post("/api/device-agent/tasks/abc/result", content=body, headers=headers)
    assert r.status_code == 401


def test_missing_nonce_401(client, devices):
    dev = devices[0]
    body = json.dumps(_payload(dev)).encode()
    headers = signed_headers(dev.serial, dev.secret, "POST", PATH, body)
    del headers["X-Nonce"]
    r = client.post(PATH, content=body, headers=headers)
    assert r.status_code == 401 and r.json()["data"]["reason"] == "MISSING_AUTH_HEADERS"


def test_replay_same_nonce_401(client, devices):
    dev = devices[0]
    body = json.dumps(_payload(dev)).encode()
    headers = signed_headers(dev.serial, dev.secret, "POST", PATH, body)
    assert client.post(PATH, content=body, headers=headers).status_code == 200
    r = client.post(PATH, content=body, headers=headers)
    assert r.status_code == 401 and r.json()["data"]["reason"] == "NONCE_REUSED"


def test_signature_covers_serial_and_nonce(client, devices):
    dev = devices[0]
    body = json.dumps(_payload(dev)).encode()
    headers = signed_headers(dev.serial, dev.secret, "POST", PATH, body)
    headers["X-Nonce"] = "another-nonce-123"
    assert client.post(PATH, content=body, headers=headers).status_code == 401


def test_validation_error_is_400_with_envelope(devices):
    r = devices[0].post(PATH, {"serialNo": devices[0].serial})
    assert r.status_code == 400
    assert r.json()["status"] == 400
    assert any(e["field"] == "currentVersion" for e in r.json()["data"])
