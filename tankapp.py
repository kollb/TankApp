#!/usr/bin/env python3
"""Bundled setup/operations. Standard library only; no PC venv required."""

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

try:
    import math
except ImportError as _exc:
    # Interpreter built for a different system (NAS case: newer glibc, so even
    # ``import math`` fails with e.g. "version `GLIBC_2.44' not found" from
    # libm). No TankApp command can run on such an interpreter; fail with
    # guidance instead of a raw traceback that looks like a TankApp bug.
    sys.stderr.write(
        f"TankApp: Dieses Python ({sys.executable}) kann die eigene "
        f"Standardbibliothek nicht laden: {_exc}\n"
        "Das Python wurde für ein anderes System gebaut (typisch: auf dem NAS "
        "für eine neuere glibc, z. B. Fehler `GLIBC_2.44' von libm) und passt "
        "nicht zu diesem Gerät. Kein TankApp-Codefehler; nichts wurde verändert.\n"
        "Abhilfe: ein zur System-glibc passendes python3 verwenden; glibc nie von "
        "Hand aktualisieren. Siehe docs/betrieb/INSTALL.md, Abschnitt "
        "„Störungsfall NAS: unpassendes Python“.\n"
    )
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "data-tools"
sys.path.insert(0, str(TOOLS))

from polling_plan import (  # noqa: E402
    active_polling,
    atomic_json,
    collector_lock,
    validate_sets,
)

ACTIVE = active_polling(ROOT)  # B14: data/analysis/, alter docs/analysis-Pfad geduldet
LOCAL = ROOT / "analysis/config.local.json"


def _robust_json_load(path: Path) -> dict:
    """Robustes JSON-Lesen: utf-8(-sig) primär, fallback cp1252/latin1 für alte latin1-Dateien (0xfc für ü).
    Repariert auch mojibake (GÃ¼tersloh → Gütersloh)."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8"):
        try:
            text = raw.decode(enc)
            return json.loads(text)
        except UnicodeDecodeError:
            continue
        except json.JSONDecodeError:
            raise
    for enc in ("cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            try:
                maybe = text.encode(enc).decode("utf-8")
                if maybe != text:
                    text = maybe
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            return json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    raise ValueError(
        f"{path}: ungültiges JSON/Encoding (utf-8 erwartet, auch latin1 versucht)"
    )


def run_tool(name, args):
    subprocess.run(
        [sys.executable, str(TOOLS / name), *map(str, args)], cwd=ROOT, check=True
    )


def netrc_args(explicit=None):
    candidates = (
        [Path(explicit)]
        if explicit
        else [
            ROOT / "data/_netrc",
            ROOT / "data/.netrc",
            ROOT / "_netrc",
            ROOT / ".netrc",
            Path.home() / ".netrc",
            Path.home() / "_netrc",
        ]
    )
    for path in candidates:
        if path.is_file():
            return ["--netrc", str(path.resolve())]
    if explicit:
        raise ValueError("Die angegebene netrc-Datei fehlt.")
    return []


def date_files(directory, kind):
    found = {}
    for path in directory.glob(f"{kind}/**/*-{kind}.csv*"):
        if not path.name.endswith((".csv", ".csv.gz")) or path.stat().st_size == 0:
            continue
        try:
            found[dt.date.fromisoformat(path.name[:10])] = path
        except ValueError:
            continue
    return found


def prune_history_archive(archive, cutoff: dt.date) -> int:
    """Delete completed raw price/station days strictly before cutoff."""
    archive = Path(archive)
    removed = 0
    for kind in ("prices", "stations"):
        for path in archive.glob(f"{kind}/**/*-{kind}.csv*"):
            if not path.name.endswith((".csv", ".csv.gz")):
                continue
            try:
                day = dt.date.fromisoformat(path.name[:10])
            except ValueError:
                continue
            if day < cutoff:
                path.unlink()
                removed += 1
    return removed


def prune_archive_cache(cache, cutoff: dt.date) -> int:
    """Drop derived daily cache files for dates outside the retained archive."""
    cache = Path(cache)
    removed = 0
    if not cache.exists():
        return 0
    for path in cache.rglob("*"):
        if not path.is_file() or path.name.endswith(".tmp"):
            continue
        try:
            day = dt.date.fromisoformat(path.name[:10])
        except ValueError:
            continue
        if day < cutoff and path.suffix in {".json", ".gz", ".csv"}:
            path.unlink()
            removed += 1
    return removed


def history_sync(args, today=None):
    """Sync missing archive days, optionally enforcing a rolling retention window."""
    if not 1 <= args.days <= 7300:
        raise ValueError("--days muss zwischen 1 und 7300 liegen.")
    archive = args.archive_dir.resolve()
    # State/lock may live apart from the archive, so hourly bookkeeping never
    # touches a sleeping archive disk (e.g. Unraid HDD pools).
    state_dir = Path(getattr(args, "state_dir", None) or (archive / ".sync")).resolve()
    stop = (today or dt.date.today()) - dt.timedelta(days=1)
    state_path = state_dir / "state.json"
    state = _robust_json_load(state_path) if state_path.exists() else {}
    # A run complete through yesterday implies no newer archive day can exist;
    # skip entirely (no archive I/O) until the next day, --since or --force.
    if (
        isinstance(state, dict)
        and state.get("last_complete_until") == str(stop)
        and not args.since
        and not getattr(args, "force", False)
    ):
        print(
            f"NAS-Archiv aktuell: vollständig bis {stop}, keine neue Tagesdatei möglich. "
            "Archiv nicht angefasst (Erzwingen: --force)."
        )
        return 0
    # Same OS-lock primitive as the collector, but in an independent directory.
    with collector_lock(state_dir, label="Archiv-Sync"):
        archive.mkdir(parents=True, exist_ok=True)
        requested = (
            dt.date.fromisoformat(args.since)
            if args.since
            else stop - dt.timedelta(days=args.days - 1)
        )
        if requested > stop:
            raise ValueError("Archivbeginn muss spätestens gestern sein.")
        rolling_days = state.get("archive_retention_days")
        rolling = (
            not args.since
            and isinstance(rolling_days, int)
            and not isinstance(rolling_days, bool)
            and 1 <= rolling_days <= 7300
        )
        if rolling:
            # nas-up established a bounded rolling window. Do not let a legacy
            # CLI --days value, old watermark or older file recreate data
            # outside it.
            start = stop - dt.timedelta(days=rolling_days - 1)
            prune_history_archive(archive, start)
        else:
            # Legacy/unbounded sync preserves old gaps unless the operator
            # explicitly opted into the rolling retention policy via nas-up.
            start = min(
                requested,
                dt.date.fromisoformat(state.get("archive_since", str(requested))),
            )
            existing = date_files(archive, "prices")
            if existing:
                start = min(start, min(existing))
        state.update(
            archive_since=str(start),
            requested_until=str(stop),
            **({"archive_retention_days": rolling_days} if rolling else {}),
            status="running",
            last_attempt_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        )
        atomic_json(state_path, state)
        error = None
        try:
            run_tool(
                "fetch_history.py",
                [
                    "--kind",
                    "both",
                    "--since",
                    start,
                    "--until",
                    stop,
                    "--outdir",
                    archive,
                    "--no-prompt",
                    "--quiet",
                    "--reuse-existing-format",
                    *netrc_args(args.netrc),
                ],
            )
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            error = type(exc).__name__  # Never copy credentials/URLs from exceptions.
        files = {kind: date_files(archive, kind) for kind in ("prices", "stations")}
        gaps = []
        day = start
        while day <= stop:
            for kind in files:
                if day not in files[kind]:
                    gaps.append(f"{day}:{kind}")
            day += dt.timedelta(days=1)
        complete = not error and not gaps
        state.update(
            status="complete" if complete else "incomplete",
            missing_files=len(gaps),
            first_missing=gaps[:30],
            error=error,
            checked_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        )
        if complete:
            state["last_complete_until"] = str(stop)
        atomic_json(state_path, state)
        print(
            f"NAS-Archiv {start} bis {stop}: {state['status']}, {len(gaps)} fehlende Tagesdateien."
        )
        print(f"Preise + Stationen: {archive}; Status: {state_path}")
        print(
            "Vorhandenes bleibt erhalten. Nächster Lauf ergänzt fehlende Dateien, auch alte Lücken."
        )
        return 0 if complete else 2


def add_city(args):
    """Fast provisional selection from station metadata, no price-history prerequisite."""
    from discover_stations import (
        dedupe_same_place,
        haversine_km,
        select_polling_set,
        stations_from_csv,
    )

    if not 1 <= args.size <= 10 or not 0 < args.radius <= 25:
        raise ValueError("1–10 Stationen und Radius größer 0 bis 25 km erforderlich.")
    if args.out.resolve() in {args.polling.resolve(), args.config.resolve()}:
        raise ValueError(
            "Vorschlag darf weder aktive Auswahl noch Ankerkonfiguration überschreiben."
        )
    active = _robust_json_load(args.polling)
    validate_sets(active)
    if args.city in active["sets"]:
        raise ValueError(
            "Stadt ist bereits enthalten; bestehende Auswahl wird nicht neu ersetzt."
        )
    config = _robust_json_load(args.config) if args.config.exists() else {}
    anchor = config.get("home", {}).get(args.city)
    if anchor is None:
        print(
            f"Einmaliger Anker für {args.city}; Eingabe bleibt lokal, keine Geocoding-Abfrage."
        )
        anchor = [
            float(input("Breitengrad (Dezimalpunkt): ")),
            float(input("Längengrad (Dezimalpunkt): ")),
        ]
    if (
        not isinstance(anchor, list)
        or len(anchor) != 2
        or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in anchor)
        or not (47 <= anchor[0] <= 56 and 5 <= anchor[1] <= 16)
    ):
        raise ValueError(
            "Bitte einen gültigen deutschen Anker lokal eintragen (keine 0/0-Platzhalter)."
        )
    # Configuration is saved only after a successful station selection.
    stations = args.stations
    if stations is None:
        # Can point at the NAS archive; never needs a price-history download.
        pool = date_files(args.archive_dir, "stations")
        stations = pool[max(pool)] if pool else None
        if not stations:
            run_tool(
                "fetch_history.py",
                [
                    "--stations-latest",
                    "--outdir",
                    args.archive_dir,
                    "--no-prompt",
                    *netrc_args(args.netrc),
                ],
            )
            pool = date_files(args.archive_dir, "stations")
            stations = pool[max(pool)] if pool else None
    if not stations:
        raise ValueError(
            "Keine Stationsliste verfügbar; bestehendes Polling unverändert."
        )
    candidates = []
    occupied = {
        uid.lower()
        for group in active["sets"].values()
        for uid in (
            group.get("batch") or [s["uuid"] for s in group.get("stations", [])]
        )
    }
    for station in stations_from_csv(stations).values():
        distance = haversine_km(*anchor, station["lat"], station["lon"])
        if distance <= args.radius and station["uuid"].lower() not in occupied:
            candidates.append({**station, "dist_km": round(distance, 3)})
    candidates.sort(key=lambda item: item["dist_km"])
    chosen = select_polling_set(dedupe_same_place(candidates, 1.5), args.size, set())
    if not chosen:
        raise ValueError(
            "Keine passenden Stationen im Radius; aktive Auswahl bleibt unverändert."
        )
    group = {
        "label": args.city,
        "anchor": anchor,
        "stations": chosen,
        "batch": [s["uuid"] for s in chosen],
        "selection": "provisional-nearby",
    }
    combined = {
        **active,
        "sets": {**active["sets"], args.city: group},
        "proposal": True,
        "request_interval_seconds": 300,
    }
    validate_sets(combined)
    config.setdefault("home", {})[args.city] = anchor
    if args.city == "Gütersloh":
        config.setdefault("subdiv", {})[args.city] = "NW"
    atomic_json(args.config, config)
    atomic_json(args.out, combined)
    print(
        f"{args.city}: {len(chosen)} vorläufige Stationen; vorhandene Sets unverändert übernommen."
    )
    print(f"Gemeinsamer Vorschlag: {args.out}")
    print(
        f"Ein Request alle 5 Minuten; jede Stadt etwa alle {len(combined['sets']) * 5} Minuten."
    )
    for station in chosen:
        print(
            f"  {station['brand']} {station['name']} – {station['dist_km']:.1f} km Luftlinie"
        )
    print("Noch keine billigste-Stations-/Umwegempfehlung. Aktivierung nur auf dem Pi.")
    return 0


def activate(args):
    """Use only on the existing Pi installation; rollback if restart fails."""
    if os.name != "posix" or os.geteuid() != 0:
        raise ValueError(
            "Auf dem Pi mit sudo ausführen; PC startet keine produktiven Dienste."
        )
    proposal = _robust_json_load(args.proposal)
    validate_sets(proposal)
    old = _robust_json_load(ACTIVE)
    validate_sets(old)
    # This bundled path adds a city; changing/removing old stations is a separate operation.
    for city, group in old["sets"].items():
        if proposal["sets"].get(city) != group:
            raise ValueError(
                f"Bestehendes Set {city} wäre verändert. Aktivierung abgebrochen."
            )
    command = subprocess.run(
        ["systemctl", "show", "tankapp-collector", "--property=ExecStart", "--value"],
        text=True,
        capture_output=True,
        check=True,
    ).stdout
    if (
        str(ROOT / "data-tools/collect_prices.py") not in command
        or "--poll-city" in command
        or "--poll-json" in command
    ):
        raise ValueError(
            "Collector-Unit hat einen Sonderstartpfad/Stadtfilter. Vor Aktivierung prüfen; nichts geändert."
        )
    for service in ("tankapp-collector", "tankapp-uploader"):
        subprocess.run(["systemctl", "is-active", "--quiet", service], check=True)
    original_stat = ACTIVE.stat()
    backup = (
        ROOT
        / "data/setup"
        / f"polling-backup-{dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    )
    atomic_json(backup, old)

    def install(payload):
        atomic_json(ACTIVE, payload)
        os.chown(ACTIVE, original_stat.st_uid, original_stat.st_gid)
        os.chmod(ACTIVE, original_stat.st_mode & 0o777)

    subprocess.run(["systemctl", "stop", "tankapp-collector"], check=True)
    try:
        install({**proposal, "proposal": False})
        subprocess.run(
            ["systemctl", "restart", "tankapp-collector", "tankapp-uploader"],
            check=True,
        )
        for service in ("tankapp-collector", "tankapp-uploader"):
            subprocess.run(["systemctl", "is-active", "--quiet", service], check=True)
    except (subprocess.CalledProcessError, OSError):
        install(old)
        subprocess.run(
            ["systemctl", "restart", "tankapp-collector", "tankapp-uploader"],
            check=True,
        )
        raise ValueError(
            "Neustart fehlgeschlagen; vorherige Auswahl wiederhergestellt."
        ) from None
    print(f"Gemeinsames Polling aktiviert, Dienste neu gestartet. Sicherung: {backup}")
    print(
        "Dienststart ist noch kein Preisnachweis; beide Städte im Uploader/InfluxDB prüfen."
    )
    return 0


def serve_app(args):
    from app.config import Settings
    from app.server import serve

    serve(Settings.from_env(), args.host, args.port, args.jobs)
    return 0


def nas_up(args):
    from app.nas import up

    return up(args)


def nas_update(args):
    from app.nas import update

    return update(args)


def refresh_models(args):
    from dataclasses import replace
    from app.config import Settings
    from app.worker import run

    settings = Settings.from_env()
    overrides = {
        name: value
        for name, value in {
            "archive": args.archive_dir,
            "data": args.data_dir,
            "polling": args.polling,
            "influx_env": args.influx_env,
        }.items()
        if value is not None
    }
    return run("models", replace(settings, **overrides))


def _khpv_parse_until(value: str) -> str:
    """Parse --until (YYYY-MM-DD oder ISO lokal) als Berlin-Wandzeit."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("khpv: --until fehlt.")
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        return raw + "T23:59"
    return raw


def _khpv_load_file(path):
    import json as _json

    from app import khpv as khpv_mod

    p = Path(path)
    if not p.exists():
        return khpv_mod.validate_config(khpv_mod._default_config())
    raw = _json.loads(p.read_text(encoding="utf-8"))
    return khpv_mod.validate_config(raw)


def _khpv_save(path, config):
    import datetime as _dt
    from zoneinfo import ZoneInfo as _ZoneInfo

    from app import khpv as khpv_mod

    cfg = dict(config)
    cfg["updated_at"] = (
        _dt.datetime.now(_dt.timezone.utc)
        .astimezone(_ZoneInfo("Europe/Berlin"))
        .isoformat(timespec="seconds")
    )
    cfg.setdefault("updated_by", "cli")
    khpv_mod.save_config(cfg, Path(path))
    # Return the written config (without env override).
    return khpv_mod.validate_config(cfg)


def khpv_command(args):
    import json as _json
    import datetime as _dt
    from zoneinfo import ZoneInfo as _ZoneInfo

    from app import khpv as khpv_mod
    from app.config import Settings

    settings = Settings.from_env()
    path = khpv_mod.resolve_config_path(settings=settings)
    cmd = args.khpv_command

    if cmd == "status":
        effective = khpv_mod.load_config(settings=settings)
        now = _dt.datetime.now(_ZoneInfo("Europe/Berlin"))
        print(f"KHPV-Status ({path})")
        env = os.environ.get("TANKAPP_KHPV", "").strip()
        if env:
            print(f"  env TANKAPP_KHPV={env!r} (wirkt als Override)")
        print(f"  mode:             {effective.get('mode')}")
        print(f"  legal_status:     {effective.get('legal_status')}")
        print(f"  valid_from:       {effective.get('valid_from')}")
        print(f"  valid_until:      {effective.get('valid_until')}")
        print(f"  extended_until:   {effective.get('extended_until')}")
        print(
            f"  effective_until:  {khpv_mod.effective_until(effective).astimezone(_ZoneInfo('Europe/Berlin')).strftime('%Y-%m-%dT%H:%M')}"
        )
        print(f"  max_cap_age_days: {effective.get('max_cap_age_days')}")
        print(f"  fuels:            {','.join(effective.get('fuels') or [])}")
        caps = effective.get("caps") or []
        print(f"  caps:             {len(caps)} Eintrag/Einträge")
        next_changes = []
        for fuel in effective.get("fuels") or []:
            st = khpv_mod.state_for(effective, fuel, now)
            cap = khpv_mod.cap_for(effective, fuel, now)
            if cap is None:
                fuel_caps = [
                    c for c in (effective.get("caps") or []) if c.get("fuel") == fuel
                ]
                if fuel_caps:
                    last = fuel_caps[-1]
                    src = last.get("source") or "-"
                    print(
                        f"    - {fuel}: kein aktuell gültiger Cap"
                        f" (letzter Eintrag: {float(last['value_eur_l']):.3f} EUR/L"
                        f" ab {last.get('valid_from')} | Quelle: {src})"
                    )
                else:
                    print(f"    - {fuel}: kein Cap")
            else:
                age_days = None
                try:
                    cap_from = _dt.datetime.fromisoformat(str(cap.get("valid_from")))
                    age_days = (now.date() - cap_from.date()).days
                except Exception:
                    age_days = None
                stale = ""
                try:
                    if khpv_mod.cap_is_stale(effective, cap, now):
                        stale = " (VERALTET)"
                except Exception:
                    pass
                src = cap.get("source") or "-"
                age_txt = f", Alter {age_days} Tage" if age_days is not None else ""
                print(
                    f"    - {fuel}: {float(cap['value_eur_l']):.3f} EUR/L"
                    f" gültig ab {cap.get('valid_from')}{age_txt}{stale}"
                    f" | Quelle: {src}"
                )
            if st.get("next_change_at"):
                next_changes.append(str(st["next_change_at"]))
        print(f"  next_change:      {min(next_changes) if next_changes else '-'}")
        print(
            f"  cap_source:       {_json.dumps(effective.get('cap_source') or {}, ensure_ascii=False)}"
        )
        return 0

    if cmd == "observe":
        cfg = _khpv_load_file(path)
        cfg["mode"] = "observe"
        _khpv_save(path, cfg)
        print(f"KHPV: mode=observe ({path})")
        return 0

    if cmd == "enable":
        cfg = _khpv_load_file(path)
        if args.confirmed:
            cfg["mode"] = "enforce"
            cfg["legal_status"] = "confirmed"
        else:
            cfg["mode"] = "observe"
        if args.until:
            cfg["valid_until"] = _khpv_parse_until(args.until)
            ext = cfg.get("extended_until")
            if ext:
                try:
                    new_vu = _dt.datetime.fromisoformat(str(cfg["valid_until"]))
                    ext_dt = _dt.datetime.fromisoformat(str(ext))
                    if ext_dt <= new_vu:
                        cfg["extended_until"] = None
                except Exception:
                    cfg["extended_until"] = None
        saved = _khpv_save(path, cfg)
        print(
            f"KHPV: mode={saved.get('mode')} legal_status={saved.get('legal_status')} ({path})"
        )
        return 0

    if cmd == "extend":
        cfg = _khpv_load_file(path)
        new_until = _khpv_parse_until(args.until)
        new_dt = _dt.datetime.fromisoformat(new_until)
        old_dt = _dt.datetime.fromisoformat(str(cfg.get("valid_until")))
        if not (new_dt > old_dt):
            raise ValueError("khpv: extend --until muss nach valid_until liegen.")
        cfg["extended_until"] = new_until
        saved = _khpv_save(path, cfg)
        eff = (
            khpv_mod.effective_until(saved)
            .astimezone(_ZoneInfo("Europe/Berlin"))
            .strftime("%Y-%m-%dT%H:%M")
        )
        print(
            f"KHPV: extended_until={saved.get('extended_until')} effective_until={eff} ({path})"
        )
        return 0

    if cmd == "disable":
        cfg = _khpv_load_file(path)
        cfg["mode"] = "off"
        _khpv_save(path, cfg)
        print(f"KHPV: mode=off (Cap-Historie bleibt) ({path})")
        return 0

    if cmd == "cap":
        cap_cmd = args.cap_command
        if cap_cmd == "list":
            cfg = _khpv_load_file(path)
            caps = cfg.get("caps") or []
            if not caps:
                print("KHPV: keine Caps eingetragen.")
                return 0
            for i, cap in enumerate(caps):
                src = cap.get("source") or "-"
                pub = cap.get("published_at") or "-"
                print(
                    f"[{i}] {cap.get('fuel')} {float(cap['value_eur_l']):.3f} EUR/L"
                    f" gültig ab {cap.get('valid_from')} | Quelle: {src} | published: {pub}"
                )
            return 0
        if cap_cmd == "set":
            cfg = _khpv_load_file(path)
            entry = {
                "fuel": args.fuel,
                "value_eur_l": float(args.value),
                "valid_from": str(args.valid_from).strip(),
            }
            if args.source:
                entry["source"] = str(args.source).strip()
            if args.published_at:
                entry["published_at"] = str(args.published_at).strip()
            caps = list(cfg.get("caps") or [])
            replaced = False
            for i, existing in enumerate(caps):
                if str(existing.get("fuel")) == entry["fuel"] and str(
                    existing.get("valid_from")
                ) == str(entry["valid_from"]):
                    caps[i] = {**existing, **entry}
                    replaced = True
                    break
            if not replaced:
                caps.append(entry)
            cfg["caps"] = caps
            _khpv_save(path, cfg)
            action = "aktualisiert" if replaced else "gesetzt"
            print(
                f"KHPV: Cap {action} {entry['fuel']} {entry['value_eur_l']:.3f} EUR/L"
                f" ab {entry['valid_from']} ({path})"
            )
            return 0
        if cap_cmd == "clear":
            cfg = _khpv_load_file(path)
            before = len(cfg.get("caps") or [])
            cfg["caps"] = [
                c for c in (cfg.get("caps") or []) if str(c.get("fuel")) != args.fuel
            ]
            removed = before - len(cfg["caps"])
            _khpv_save(path, cfg)
            print(f"KHPV: {removed} Cap(s) für {args.fuel} gelöscht ({path})")
            return 0

    raise ValueError(f"khpv: unbekannter Befehl {cmd!r}")


def parser():
    ap = argparse.ArgumentParser(description=__doc__)
    commands = ap.add_subparsers(dest="command", required=True)
    web = commands.add_parser(
        "serve", help="GUI + nur lesende API; NAS-Dauerbetrieb bevorzugt mit nas-up"
    )
    web.add_argument("--host", default="0.0.0.0")
    web.add_argument("--port", type=int, default=1355)
    web.add_argument(
        "--jobs", action="store_true", help="Archiv-/Modelljobs mitstarten"
    )
    nas = commands.add_parser(
        "nas-up",
        help="NAS: GUI, API und automatische Jobs gemeinsam starten/aktualisieren",
    )
    nas.add_argument("--polling", type=Path)
    nas.add_argument("--influx-env", type=Path)
    nas.add_argument("--netrc", type=Path)
    nas.add_argument("--archive-dir", type=Path)
    nas.add_argument("--runtime-dir", type=Path)
    nas.add_argument("--port", type=int)
    nas.add_argument("--uid", type=int, help="Container-UID; Unraid-Konvention: 99")
    nas.add_argument("--gid", type=int, help="Container-GID; Unraid-Konvention: 100")
    nas.add_argument("--history-days", type=int)
    nas.add_argument("--model-fuels", help="Default e10; optional e10,e5,diesel")
    nas_update_parser = commands.add_parser(
        "nas-update",
        help="NAS-Standardweg: git pull (nur Fast-Forward), neu bauen/starten, "
        "Health- und Versionsnachweis — ein Befehl",
    )
    nas_update_parser.add_argument("--polling", type=Path)
    nas_update_parser.add_argument("--influx-env", type=Path)
    nas_update_parser.add_argument("--netrc", type=Path)
    nas_update_parser.add_argument("--archive-dir", type=Path)
    nas_update_parser.add_argument("--runtime-dir", type=Path)
    nas_update_parser.add_argument("--port", type=int)
    nas_update_parser.add_argument(
        "--uid", type=int, help="Container-UID; Unraid-Konvention: 99"
    )
    nas_update_parser.add_argument(
        "--gid", type=int, help="Container-GID; Unraid-Konvention: 100"
    )
    nas_update_parser.add_argument("--history-days", type=int)
    nas_update_parser.add_argument(
        "--model-fuels", help="Default e10; optional e10,e5,diesel"
    )
    models = commands.add_parser(
        "refresh-models",
        help="Ein Rechenlauf: Export → Archiv-Ereignisse → Bootstrap → Fit/Backtest → Veröffentlichung",
    )
    models.add_argument("--archive-dir", type=Path)
    models.add_argument("--data-dir", type=Path)
    models.add_argument("--polling", type=Path)
    models.add_argument("--influx-env", type=Path)
    sync = commands.add_parser(
        "history-sync", help="NAS: Archiv initial laden und alle Lücken nachholen"
    )
    sync.add_argument("--archive-dir", type=Path, default=ROOT / "data/raw")
    sync.add_argument(
        "--days",
        type=int,
        default=365,
        help="Initialer Bestand; Default ein Jahr, keine Löschfrist",
    )
    sync.add_argument("--since", help="Alternativer früherer Archivbeginn YYYY-MM-DD")
    sync.add_argument("--netrc", type=Path)
    sync.add_argument(
        "--state-dir",
        type=Path,
        help="State-/Sperrverzeichnis; Default: <archive>/.sync",
    )
    sync.add_argument(
        "--force",
        action="store_true",
        help="Lückenprüfung erzwingen, auch wenn der letzte Lauf vollständig bis gestern war",
    )
    city = commands.add_parser(
        "add-city",
        help="Pi/NAS/PC: Stadt anhand Stationsliste vorbereiten, ohne Preisdownload",
    )
    city.add_argument("--city", default="Gütersloh")
    city.add_argument("--config", type=Path, default=LOCAL)
    city.add_argument("--polling", type=Path, default=ACTIVE)
    city.add_argument("--archive-dir", type=Path, default=ROOT / "data/raw")
    city.add_argument("--stations", type=Path)
    city.add_argument("--netrc", type=Path)
    city.add_argument("--size", type=int, default=10)
    city.add_argument("--radius", type=float, default=5)
    city.add_argument("--out", type=Path, default=ROOT / "data/setup/polling.json")
    activation = commands.add_parser(
        "activate-polling",
        help="Pi: Vorschlag sichern, installieren und Dienste neu starten",
    )
    activation.add_argument(
        "proposal", type=Path, nargs="?", default=ROOT / "data/setup/polling.json"
    )
    khpv = commands.add_parser(
        "khpv",
        help="KHPV (Höchstpreis): Status, Modus, Caps (runtime/khpv.json)",
    )
    khpv_sub = khpv.add_subparsers(dest="khpv_command", required=True)
    khpv_sub.add_parser("status", help="Aktuellen KHPV-Status anzeigen")
    khpv_sub.add_parser("observe", help="Beobachten (keine Sperre, kein Clipping)")
    enable = khpv_sub.add_parser(
        "enable", help="KHPV aktivieren (ohne --confirmed nur observe)"
    )
    enable.add_argument(
        "--confirmed",
        action="store_true",
        help="Rechtslage bestätigt => enforce (sonst observe)",
    )
    enable.add_argument("--until", help="Gültig bis (YYYY-MM-DD oder ISO, Berlin)")
    extend = khpv_sub.add_parser("extend", help="Gültigkeit verlängern")
    extend.add_argument(
        "--until", required=True, help="Neues Ende (YYYY-MM-DD oder ISO, Berlin)"
    )
    khpv_sub.add_parser("disable", help="KHPV ausschalten (Cap-Historie bleibt)")
    cap = khpv_sub.add_parser("cap", help="Amtliche Cap-Werte verwalten")
    cap_sub = cap.add_subparsers(dest="cap_command", required=True)
    cap_set = cap_sub.add_parser("set", help="Cap setzen/aktualisieren")
    cap_set.add_argument("--fuel", required=True, choices=["e5", "e10", "diesel"])
    cap_set.add_argument(
        "--value", required=True, type=float, help="Cap in EUR/L (z. B. 1.799)"
    )
    cap_set.add_argument("--valid-from", required=True, help="Gültig ab (ISO, Berlin)")
    cap_set.add_argument(
        "--source", default="", help="Quelle (z. B. MTS-K/Bundeskartellamt)"
    )
    cap_set.add_argument(
        "--published-at", default="", help="Veröffentlichungszeit (ISO)"
    )
    cap_sub.add_parser("list", help="Caps anzeigen")
    cap_clear = cap_sub.add_parser("clear", help="Caps einer Sorte löschen")
    cap_clear.add_argument("--fuel", required=True, choices=["e5", "e10", "diesel"])
    return ap


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return {
            "serve": serve_app,
            "nas-up": nas_up,
            "nas-update": nas_update,
            "refresh-models": refresh_models,
            "history-sync": history_sync,
            "add-city": add_city,
            "activate-polling": activate,
            "khpv": khpv_command,
        }[args.command](args)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        EOFError,
        subprocess.CalledProcessError,
    ) as exc:
        print(
            f"TankApp: {type(exc).__name__}: "
            + (
                str(exc)
                if isinstance(exc, ValueError)
                else "Lauf fehlgeschlagen; lokale Konfiguration/Zugriff prüfen."
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
