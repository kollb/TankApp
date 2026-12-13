from __future__ import annotations

import json

from app import khpv
from tankapp import main


def test_cli_status_enable_extend_disable_cap(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(tmp_path / "khpv.json"))
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    khpv.clear_cache()

    assert main(["khpv", "status"]) == 0
    out = capsys.readouterr().out
    assert "mode:             off" in out

    assert main(["khpv", "observe"]) == 0
    out = capsys.readouterr().out
    assert "mode=observe" in out

    assert (
        main(
            [
                "khpv",
                "cap",
                "set",
                "--fuel",
                "e10",
                "--value",
                "1.799",
                "--valid-from",
                "2027-01-01T12:00",
                "--source",
                "MTS-K/Bundeskartellamt",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Cap gesetzt" in out

    assert main(["khpv", "enable", "--confirmed", "--until", "2027-03-31"]) == 0
    out = capsys.readouterr().out
    assert "mode=enforce" in out
    assert "legal_status=confirmed" in out

    # status reflects changes without restart (fresh load)
    khpv.clear_cache()
    assert main(["khpv", "status"]) == 0
    out = capsys.readouterr().out
    assert "mode:             enforce" in out
    assert "legal_status:     confirmed" in out
    assert "1.799" in out
    assert "MTS-K/Bundeskartellamt" in out

    assert main(["khpv", "extend", "--until", "2027-06-30"]) == 0
    out = capsys.readouterr().out
    assert "extended_until=2027-06-30T23:59" in out

    assert main(["khpv", "cap", "list"]) == 0
    out = capsys.readouterr().out
    assert "e10 1.799" in out

    assert main(["khpv", "disable"]) == 0
    out = capsys.readouterr().out
    assert "mode=off" in out

    # cap history remains
    cfg = json.loads((tmp_path / "khpv.json").read_text())
    assert cfg["mode"] == "off"
    assert len(cfg["caps"]) == 1
    assert cfg["caps"][0]["fuel"] == "e10"


def test_cli_enable_without_confirmed_sets_observe(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(tmp_path / "khpv.json"))
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    khpv.clear_cache()
    assert main(["khpv", "enable"]) == 0
    out = capsys.readouterr().out
    assert "mode=observe" in out
    cfg = json.loads((tmp_path / "khpv.json").read_text())
    assert cfg["mode"] == "observe"
    assert cfg["legal_status"] != "confirmed"
