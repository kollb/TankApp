# CLAUDE.md — TankApp: Zeiger auf die Agenten-Regeln

> Stand: 11.12.2026 · App-Version **0.89.0**
> Verbindliche Arbeitsregeln und Projektüberblick stehen in
> [AGENTS.md](AGENTS.md). Diese Datei ist nur der Einstieg für Werkzeuge,
> die ausschließlich `CLAUDE.md` lesen. Menschlicher Einstieg:
> [README.md](README.md), Gesamtindex der Doku:
> [docs/README.md](docs/README.md).

## Regeln

- Lies zuerst [AGENTS.md](AGENTS.md) vollständig — bei Widerspruch gelten
  dessen Arbeitsregeln.
- Task-Abläufe stecken in den Skills unter `.agents/skills/`; Claude Code
  liest sie über die Verweise in `.claude/skills/`. Für Releases
  `tankapp-release` verwenden, für Doku-Umbauten `tankapp-doku-pflege`.
