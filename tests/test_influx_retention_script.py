import os
import subprocess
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
        'if [ "$1" = inspect ] && [ "${2:-}" = "${DOCKER_MISSING_CONTAINER:-}" ]; then exit 1; fi\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:{env['PATH']}"
    env["DOCKER_ARGS_LOG"] = str(log)
    return env, log


def test_updates_live_bucket_with_180_day_default(tmp_path):
    env, log = fake_docker(tmp_path)
    result = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        "inspect",
        "tankapp-influxdb",
        "exec",
        "tankapp-influxdb",
        "influx",
        "bucket",
        "update",
        "--org",
        "gtwrlab",
        "--name",
        "tankapp",
        "--retention",
        "4320h",
    ]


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

    invalid = subprocess.run(
        [str(SCRIPT), "0h"], env=env, capture_output=True, text=True
    )
    assert invalid.returncode == 2
    assert "positive number" in invalid.stderr
