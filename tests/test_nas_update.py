"""Deployment-Einfachheit (0.92.5): `nas-update` + Health-Nachweis in `nas-up`.

Geprüft werden die Versprechen des Standardwegs:
1. `nas-update` zieht nur Fast-Forward und bricht bei Dreck/Konflikt
   *vor* jedem Bauen ab (nichts wird angefasst).
2. `nas-up` gilt erst als erfolgreich, wenn der neue Dienst antwortet
   und Version/Commit zum Checkout passen (`_wait_for_health`).
3. Die CLI kennt beide Befehle mit denselben Optionen.
4. Nach dem Pull im selben Prozess gilt die frische Version von
   Platte, nicht die beim Start importierte Konstante (0.93.1):
   `update` reicht sie explizit an `up` durch.
"""

import argparse
import subprocess
import sys
from pathlib import Path

import pytest

import app.nas as nas

ROOT = Path(__file__).resolve().parents[1]


def _payload(version="0.92.5", commit="abc123def456"):
    return {"status": "ok", "version": {"version": version, "commit": commit}}


def test_wait_for_health_succeeds_after_retries():
    attempts = []

    def fetch(url):
        attempts.append(url)
        if len(attempts) < 3:
            raise ConnectionRefusedError("noch nicht bereit")
        return _payload()

    payload = nas._wait_for_health(
        1355,
        expect_version="0.92.5",
        expect_commit="abc123def456",
        timeout_s=10,
        interval_s=0.01,
        fetch=fetch,
        sleep=lambda _: None,
    )
    assert payload["status"] == "ok"
    assert attempts[-1] == "http://127.0.0.1:1355/api/v1/health"


def test_wait_for_health_rejects_wrong_version():
    with pytest.raises(ValueError, match="andere Version") as excinfo:
        nas._wait_for_health(
            1355,
            expect_version="0.92.5",
            fetch=lambda url: _payload(version="0.92.4"),
            sleep=lambda _: None,
        )
    # Beide Richtungen benannt: was das Image meldet, was erwartet wird —
    # und der veraltete Prozess als mögliche Ursache, statt den
    # Checkout pauschal als alt zu behaupten.
    message = str(excinfo.value)
    assert "0.92.4" in message and "0.92.5" in message
    assert "Prozess" in message


def test_wait_for_health_rejects_wrong_commit_but_tolerates_missing():
    with pytest.raises(ValueError, match="Läuft Commit"):
        nas._wait_for_health(
            1355,
            expect_commit="abc123def456",
            fetch=lambda url: _payload(commit="000000000000"),
            sleep=lambda _: None,
        )
    # Kein Commit im Image (Tarball-Deploy ohne Build-Arg): kein Fehlalarm.
    payload = nas._wait_for_health(
        1355,
        expect_commit="abc123def456",
        fetch=lambda url: _payload(commit=None),
        sleep=lambda _: None,
    )
    assert payload["status"] == "ok"


def test_wait_for_health_times_out_loudly():
    def fetch(url):
        raise ConnectionRefusedError("down")

    with pytest.raises(ValueError, match="Health-Nachweis fehlgeschlagen"):
        nas._wait_for_health(
            1355, timeout_s=0.05, interval_s=0.01, fetch=fetch, sleep=lambda _: None
        )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _repo_with_commit(tmp_path: Path) -> Path:
    repo = tmp_path / "checkout"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "code.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "eins")
    return repo


def test_update_requires_git_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(nas, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="Kein Git-Checkout"):
        nas.update(argparse.Namespace())


def test_update_aborts_on_dirty_tree_without_touching_anything(tmp_path, monkeypatch):
    repo = _repo_with_commit(tmp_path)
    (repo / "code.py").write_text("x = 2\n")  # lokale Änderung
    monkeypatch.setattr(nas, "ROOT", repo)
    called = []
    monkeypatch.setattr(nas, "up", lambda args: called.append(args))
    with pytest.raises(ValueError, match="nicht sauber"):
        nas.update(argparse.Namespace())
    assert called == []  # weder Pull noch Deploy


def test_update_pulls_ff_and_then_deploys(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(origin)],
        check=True,
        capture_output=True,
    )
    seed = _repo_with_commit(tmp_path)
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "-u", "origin", "main")

    checkout = tmp_path / "nas-checkout"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(checkout)],
        check=True,
        capture_output=True,
    )
    _git(checkout, "config", "user.email", "test@example.invalid")
    _git(checkout, "config", "user.name", "Test")

    # Neuer Stand kommt im Origin an; der NAS-Checkout hinkt hinterher.
    (seed / "code.py").write_text("x = 2\n")
    _git(seed, "commit", "-qam", "zwei")
    _git(seed, "push", "-q")

    monkeypatch.setattr(nas, "ROOT", checkout)
    deployed = []

    def fake_up(args, expect_version=None):
        deployed.append((args, expect_version))
        return 0

    monkeypatch.setattr(nas, "up", fake_up)
    args = argparse.Namespace()
    assert nas.update(args) == 0
    # Kein app/version.py im Test-Checkout: Rückfall ist die importierte
    # Konstante — durchgereicht wird sie trotzdem explizit.
    assert deployed == [(args, nas.VERSION)]
    assert (checkout / "code.py").read_text() == "x = 2\n"


def test_checkout_version_reads_fresh_from_disk(tmp_path):
    version_file = tmp_path / "app" / "version.py"
    version_file.parent.mkdir(parents=True)
    version_file.write_text('VERSION = "9.9.9"\n')
    assert nas._checkout_version(tmp_path) == "9.9.9"
    # Ohne Neuimport: Datei ändern (wie nach `git pull`) genügt.
    version_file.write_text('VERSION = "9.9.10"\n')
    assert nas._checkout_version(tmp_path) == "9.9.10"
    # Kein Literal und keine Datei: Rückfall auf die importierte Konstante.
    version_file.write_text("VERSION = compute()\n")
    assert nas._checkout_version(tmp_path) == nas.VERSION
    assert nas._checkout_version(tmp_path / "fehlt") == nas.VERSION


def test_update_after_pull_passes_fresh_disk_version_to_health_proof(
    tmp_path, monkeypatch
):
    """Regression (0.93.1): Der Pull wechselt `VERSION` auf Platte.

    Vor dem Fix verglich `up` das neue Image (2.0.0) mit der beim
    Prozessstart importierten Konstante und meldete fälschlich
    „andere Version als der Checkout“. Jetzt reicht `update` die
    frische Platten-Version explizit weiter — und der
    Health-Nachweis gegen das neue Image geht durch.
    """
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(origin)],
        check=True,
        capture_output=True,
    )
    seed = _repo_with_commit(tmp_path)
    version_file = seed / "app" / "version.py"
    version_file.parent.mkdir(parents=True)
    version_file.write_text('VERSION = "1.0.0"\n')
    _git(seed, "add", ".")
    _git(seed, "commit", "-qm", "version 1.0.0")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "-u", "origin", "main")

    checkout = tmp_path / "nas-checkout"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(checkout)],
        check=True,
        capture_output=True,
    )
    _git(checkout, "config", "user.email", "test@example.invalid")
    _git(checkout, "config", "user.name", "Test")

    # Neuer Stand kommt im Origin an; der NAS-Checkout hinkt hinterher.
    version_file.write_text('VERSION = "2.0.0"\n')
    _git(seed, "commit", "-qam", "version 2.0.0")
    _git(seed, "push", "-q")

    monkeypatch.setattr(nas, "ROOT", checkout)
    seen = {}

    def fake_up(args, expect_version=None):
        seen["expect_version"] = expect_version
        return 0

    monkeypatch.setattr(nas, "up", fake_up)
    assert nas.update(argparse.Namespace()) == 0
    assert seen["expect_version"] == "2.0.0"

    # Das frisch gebaute Image meldet 2.0.0 → Nachweis mit dem
    # durchgereichten Wert besteht; der alte Prozesswert (1.0.0,
    # Stand vor dem Pull) würde fälschlich abbrechen.
    payload = nas._wait_for_health(
        1355,
        expect_version=seen["expect_version"],
        fetch=lambda url: _payload(version="2.0.0"),
        sleep=lambda _: None,
    )
    assert payload["status"] == "ok"
    with pytest.raises(ValueError, match="andere Version"):
        nas._wait_for_health(
            1355,
            expect_version="1.0.0",
            fetch=lambda url: _payload(version="2.0.0"),
            sleep=lambda _: None,
        )


def test_nas_update_cli_help_lists_shared_options():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tankapp.py"), "nas-update", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--polling" in proc.stdout
    assert "--model-fuels" in proc.stdout
