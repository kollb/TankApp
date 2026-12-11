"""Agenten-Anleitung und Skills bleiben eine Wahrheit (offener Skills-Standard).

Befund dieser Änderung: ``CLAUDE.md`` war Zeile für Zeile eine Kopie von
``AGENTS.md`` — zwei „verbindliche“ Regeldateien, von denen nur eine bei der
nächsten Änderung nachgezogen wird. ``AGENTS.md`` kann eine Skill-Datei nicht
ersetzen: Es lädt in jeder Sitzung voll, ein Skill nur über seine
``description``. Dauerregeln bleiben in ``AGENTS.md``, Task-Abläufe liegen als
``SKILL.md`` unter ``.agents/skills/`` (von Codex, Copilot, Cursor u. a. gelesen;
Claude Code liest sie über die Verweise in ``.claude/skills/``).

Diese Datei hält den Zustand: eine Regelquelle, gültige Frontmatter, kein
Duplikat, erreichbare Verweise — für jedes Werkzeug im Checkout.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "AGENTS.md"
CLAUDE = ROOT / "CLAUDE.md"
SKILL_DIRS = (ROOT / ".agents" / "skills", ROOT / ".claude" / "skills")
NAME = re.compile(r"^name:\s*(\S+)\s*$", re.MULTILINE)
DESCRIPTION = re.compile(r"^description:\s*(.+)$", re.MULTILINE)
LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")


def _skill_files() -> list[Path]:
    return sorted(path for root in SKILL_DIRS for path in root.glob("*/SKILL.md"))


def _frontmatter(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path}: fehlendes YAML-Frontmatter"
    block, sep, _ = text[4:].partition("\n---\n")
    assert sep, f"{path}: Frontmatter nicht geschlossen"
    return block


def test_claude_verweist_statt_zu_duplizieren() -> None:
    """Zwei volle Kopien derselben Regeln driften — eine Regelquelle genügt."""
    agents = AGENTS.read_text(encoding="utf-8")
    claude = CLAUDE.read_text(encoding="utf-8")
    assert "AGENTS.md" in claude
    assert len(claude.splitlines()) < 40, (
        "CLAUDE.md wächst wieder zur zweiten Regelsammlung — Regeln gehören "
        "in AGENTS.md, Task-Abläufe in Skills"
    )
    # Der Text von AGENTS.md darf nicht (nahezu) erneut in CLAUDE.md stehen.
    first_heading = next(line for line in agents.splitlines() if line.startswith("## "))
    assert first_heading not in claude


def test_jeder_skill_haelt_den_offenen_standard_ein() -> None:
    """Nur die sechs Spec-Felder, Name = Ordnername, Beschreibung ≤ 1024."""
    allowed = {
        "name",
        "description",
        "license",
        "compatibility",
        "metadata",
        "allowed-tools",
    }
    files = _skill_files()
    assert files, "keine Skills gefunden"
    for path in files:
        block = _frontmatter(path)
        keys = {
            line.split(":", 1)[0].strip() for line in block.splitlines() if line.strip()
        }
        assert keys <= allowed, (
            f"{path}: Felder außerhalb der Spec: {sorted(keys - allowed)}"
        )
        name = NAME.search(block)
        assert name, f"{path}: name fehlt"
        assert name.group(1) == path.parent.name, f"{path}: name ≠ Ordnername"
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name.group(1)), (
            f"{path}: name {name.group(1)!r} verletzt die Namensregeln"
        )
        assert len(name.group(1)) <= 64
        description = DESCRIPTION.search(block)
        assert description, f"{path}: description fehlt"
        assert len(description.group(1)) <= 1024
        kopf = "\n".join(path.read_text(encoding="utf-8").splitlines()[:10])
        assert "Stand:" in kopf, f"{path}: Stand-Zeile fehlt"


def test_skill_groesse_bleibt_progressiv_ladbar() -> None:
    """Empfehlung der Spec: unter 500 Zeilen, sonst wird die Aktivierung teuer."""
    for path in _skill_files():
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines < 300, f"{path}: {lines} Zeilen — Details in references/ auslagern"


def test_skill_verweise_loesen_auf() -> None:
    """Claude Code liest nur .claude/skills — jeder Verweis muss auflösen.

    Die Verweise in ``.claude/skills`` müssen auf die Quelle zeigen (keine
    Kopie), und alle relativen Links beider Skill-Ordner müssen gültig sein;
    ``tests/test_operations.py`` prüft nur Root- und ``docs/``-Markdown.
    """
    agents_skills = {
        path.parent.name for path in (ROOT / ".agents/skills").glob("*/SKILL.md")
    }
    claude_skills = ROOT / ".claude/skills"
    assert {
        path.parent.name for path in claude_skills.glob("*/SKILL.md")
    } == agents_skills
    for path in claude_skills.glob("*/SKILL.md"):
        assert "AGENTS.md" in path.read_text(encoding="utf-8"), path
    for path in _skill_files():
        for _, destination in LINK.findall(path.read_text(encoding="utf-8")):
            url = destination.split("#", 1)[0]
            if url.startswith(("http:", "https:", "mailto:")):
                continue
            assert (path.parent / url).resolve().exists(), (
                f"{path}: toter Verweis {destination}"
            )


def test_agents_md_listet_beide_skills() -> None:
    """Die Regeldatei nennt jeden Skill — sonst kennt kein Agent den Ablauf."""
    text = AGENTS.read_text(encoding="utf-8")
    for path in _skill_files():
        if ".agents" in path.parts:
            assert f".agents/skills/{path.parent.name}/SKILL.md" in text, (
                f"{path.parent.name} fehlt in AGENTS.md"
            )
