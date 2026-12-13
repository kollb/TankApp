from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from app import khpv
from app.config import Settings
from app.data import LiveData
from app.server import make_server


def _settings(tmp_path, *, read_token=""):
    (tmp_path / "raw").mkdir(parents=True, exist_ok=True)
    (tmp_path / "web").mkdir(parents=True, exist_ok=True)
    return Settings(
        data=tmp_path,
        archive=tmp_path / "raw",
        polling=tmp_path / "polling.json",
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "_netrc",
        static=tmp_path / "web",
        read_token=read_token,
    )


def _start_server(settings):
    data = LiveData(settings)
    server = make_server(settings, host="127.0.0.1", port=0, data=data)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, port


def _post_json(port, path, payload, *, token=None):
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_khpv_endpoint_absent_without_read_token(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    khpv.clear_cache()
    settings = _settings(tmp_path, read_token="")
    server, _, port = _start_server(settings)
    try:
        status, payload = _post_json(
            port,
            "/api/v1/system/khpv",
            {"target_mode": "observe", "confirm": "KHPV deeskalieren"},
        )
        assert status == 404
        assert payload["error_code"] == "not_found"
    finally:
        server.shutdown()
        server.server_close()


def test_khpv_deescalate_enforce_to_observe(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    khpv_path = tmp_path / "runtime" / "khpv.json"
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(khpv_path))
    khpv.clear_cache()
    khpv.save_config(
        {
            "schema": 1,
            "mode": "enforce",
            "legal_status": "confirmed",
            "valid_from": "2027-01-01T00:00",
            "valid_until": "2027-03-31T23:59",
            "extended_until": None,
            "fuels": ["e5", "e10", "diesel"],
            "max_cap_age_days": 7,
            "cap_source": {"kind": "manual"},
            "caps": [
                {
                    "fuel": "e10",
                    "value_eur_l": 1.799,
                    "valid_from": "2027-01-01T12:00",
                    "source": "MTS-K",
                }
            ],
        },
        khpv_path,
    )
    settings = _settings(tmp_path, read_token="secret-token")
    server, _, port = _start_server(settings)
    try:
        # wrong token
        status, payload = _post_json(
            port,
            "/api/v1/system/khpv",
            {"target_mode": "observe", "confirm": "KHPV deeskalieren"},
            token="wrong",
        )
        assert status == 401

        # missing confirm
        status, payload = _post_json(
            port,
            "/api/v1/system/khpv",
            {"target_mode": "observe", "confirm": "ja"},
            token="secret-token",
        )
        assert status == 400
        assert payload["error_code"] == "confirm_required"

        # escalation forbidden
        status, payload = _post_json(
            port,
            "/api/v1/system/khpv",
            {"target_mode": "enforce", "confirm": "KHPV deeskalieren"},
            token="secret-token",
        )
        assert status == 400
        assert payload["error_code"] == "deescalation_only"

        # actual de-escalation
        status, payload = _post_json(
            port,
            "/api/v1/system/khpv",
            {"target_mode": "observe", "confirm": "KHPV deeskalieren"},
            token="secret-token",
        )
        assert status == 200
        assert payload["ok"] is True
        assert payload["previous_mode"] == "enforce"
        assert payload["mode"] == "observe"

        # file was written, cap history preserved
        saved = json.loads(khpv_path.read_text())
        assert saved["mode"] == "observe"
        assert len(saved["caps"]) == 1
        assert saved["caps"][0]["source"] == "MTS-K"

        # audit line written
        audit = (
            (tmp_path / "runtime" / "khpv-audit.jsonl").read_text().strip().splitlines()
        )
        assert len(audit) == 1
        rec = json.loads(audit[0])
        assert rec["action"] == "deescalate"
        assert rec["from_mode"] == "enforce"
        assert rec["to_mode"] == "observe"
        assert rec["actor"] == "gui-deescalate"
    finally:
        server.shutdown()
        server.server_close()
