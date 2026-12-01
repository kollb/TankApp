"""Wächter für den A/B-Backtest (Phase 2): der Lauf bleibt entscheidbar.

Der Test fährt ``data-tools/ab_backtest.py`` als echten Prozess auf dem
reduzierten, aber entscheidungsfähigen Fixture — nicht auf einem Modell-Mock.
Damit fällt eine Regression der Niveau-Entkopplung in der CI auf, ohne dass
jemand daran denken muss, den Bericht von Hand zu erzeugen.

Geprüft wird der **statistische Kern**, nicht die Kopfzeile: An sichtbaren
Niveauwechsel-Ursprüngen muss B bei +1 h und +3 h signifikant besser sein
(95-%-Block-KI ohne 0), und das Urteil darf nicht auf „nein“ stehen. Steht es
auf „ohne Aussage“, ist das kein Fehlschlag — dann trägt die Stichprobe die
Frage nicht, und das ist ein ehrliches Ergebnis, kein Regressionsbefund.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "data-tools/ab_backtest.py"


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    out = tmp_path_factory.mktemp("ab") / "report.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--origin-times",
            "12:30,15:30",
            "--bootstrap-samples",
            "100",
            "--block-samples",
            "500",
            "--json",
            str(out),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Modell B als Standard" in proc.stdout
    return json.loads(out.read_text(encoding="utf-8"))


def test_ab_run_is_not_a_regression(report):
    verdict = report["verdict"]
    assert verdict["status"] != "rejected", verdict["reason"]
    assert report["summary"]["n_level_change_points"] >= 10


@pytest.mark.parametrize("horizon", ["1h", "3h"])
def test_b_is_significantly_better_on_visible_level_changes(report, horizon):
    """Der Kern der Abnahme: MAE-Differenz B − A schließt 0 in Richtung B aus."""
    check = report["verdict"]["criteria"]["per_horizon"][horizon]
    assert check["role"] == "primary"
    assert check["evidence"] in {"sufficient", "partial"}
    paired = report["summary"]["horizons"][horizon]["paired"]["level_change"]["mae_ct"]
    assert paired["mean"] < 0.0
    assert paired["ci_high"] < 0.0, paired


def test_verdict_is_reproducible_and_strict_mode_alarms(tmp_path):
    """Zweimal derselbe Lauf: gleiche Zahlen — und ``--strict`` meldet es.

    Ein kleiner, absichtlich knapper Lauf (7 Tage Holdout): Er ist
    deterministisch, aber **nicht** entscheidbar. Genau das prüft der Test —
    gleiches Urteil in beiden Läufen und ein Exit-Code für den Timer, ohne
    dass jemand den Bericht liest.
    """
    command = [
        sys.executable,
        str(TOOL),
        "--origin-times",
        "15:30",
        "--holdout-days",
        "7",
        "--bootstrap-samples",
        "100",
        "--block-samples",
        "200",
        "--strict",
    ]
    runs = []
    for index in range(2):
        out = tmp_path / f"ab_{index}.json"
        proc = subprocess.run(
            [*command, "--json", str(out)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=900,
        )
        payload = json.loads(out.read_text(encoding="utf-8"))
        payload.pop("meta", None)
        runs.append((proc, payload))
    assert runs[0][1] == runs[1][1]
    first = runs[0]
    if first[1]["verdict"]["status"] == "adopted":  # pragma: no cover - Fixture
        pytest.skip("Fixture war entscheidbar; der strenge Pfad ist dann grün.")
    assert first[0].returncode == 1
    assert "Strenger Modus" in first[0].stdout
