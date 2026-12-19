import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ops/nas/influxdb/set-retention.sh"


def fake_docker(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "docker-args"
    docker = bindir / "docker"
    docker.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$@" >> "$DOCKER_ARGS_LOG"\n'
        'if [ "$1" = inspect ] && [ "${2:-}" = "${DOCKER_MISSING_CONTAINER:-}" ]; then exit 1; fi\n'
        'if [ "$1" = exec ] && [ "${4:-}" = bucket ] && [ "${5:-}" = list ]; then printf \'[{"id":"bucket-id-123","name":"%s"}]\\n\' "$9"; fi\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:{env['PATH']}"
    env["DOCKER_ARGS_LOG"] = str(log)
    return env, log


def test_updates_live_bucket_with_180_day_default(tmp_path):
    env, log = fake_docker(tmp_path)
    env["DOCKER_MISSING_CONTAINER"] = "Influxdb"
    result = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    args = log.read_text(encoding="utf-8").splitlines()
    assert args[:4] == [
        "inspect",
        "tankapp-influxdb",
        "inspect",
        "Influxdb",
    ]
    assert args[4:11] == [
        "exec",
        "tankapp-influxdb",
        "influx",
        "bucket",
        "list",
        "--org",
        "gtwrlab",
    ]
    assert args[11:15] == ["--name", "tankapp", "--json", "exec"]
    update_at = args.index("update")
    assert args[update_at - 1 : update_at + 5] == [
        "bucket",
        "update",
        "--id",
        "bucket-id-123",
        "--retention",
        "4320h",
    ]
    delete_at = args.index("delete")
    assert args[delete_at - 3 : delete_at + 9] == [
        "exec",
        "tankapp-influxdb",
        "influx",
        "delete",
        "--org",
        "gtwrlab",
        "--bucket",
        "tankapp",
        "--start",
        "1970-01-01T00:00:00Z",
        "--stop",
        args[delete_at + 8],
    ]
    cutoff = datetime.fromisoformat(args[delete_at + 8].replace("Z", "+00:00"))
    expected_cutoff = datetime.now(timezone.utc) - timedelta(days=180)
    assert abs((cutoff - expected_cutoff).total_seconds()) < 5


def test_refuses_to_guess_when_both_influxdb_containers_are_running(tmp_path):
    env, log = fake_docker(tmp_path)
    result = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True)

    assert result.returncode == 1
    assert "Both tankapp-influxdb and Influxdb" in result.stderr
    assert "update" not in log.read_text(encoding="utf-8").splitlines()


def test_auto_detects_shared_influxdb_container_name(tmp_path):
    env, log = fake_docker(tmp_path)
    env["DOCKER_MISSING_CONTAINER"] = "tankapp-influxdb"
    result = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert "Influxdb" in log.read_text(encoding="utf-8").splitlines()
    assert result.stdout.count("container: Influxdb") == 1


def test_accepts_custom_settings_and_rejects_invalid_retention(tmp_path):
    env, log = fake_docker(tmp_path)
    result = subprocess.run(
        [str(SCRIPT), "8760h", "example-org", "other-bucket", "influx-custom"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "influx-custom" in log.read_text(encoding="utf-8")
    assert "8760h" in log.read_text(encoding="utf-8")

    env["TANKAPP_INFLUX_ORG"] = "custom-org"
    env["TANKAPP_INFLUX_BUCKET"] = "custom-bucket"
    env["DOCKER_MISSING_CONTAINER"] = "Influxdb"
    env_log = tmp_path / "env-docker-args"
    env["DOCKER_ARGS_LOG"] = str(env_log)
    configured = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True)
    assert configured.returncode == 0, configured.stderr
    configured_args = env_log.read_text(encoding="utf-8").splitlines()
    assert "custom-org" in configured_args
    assert "custom-bucket" in configured_args

    invalid = subprocess.run(
        [str(SCRIPT), "0h"], env=env, capture_output=True, text=True
    )
    assert invalid.returncode == 2
    assert "positive number" in invalid.stderr
