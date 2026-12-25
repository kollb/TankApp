#!/usr/bin/env bash
# Run from the isolated PR A/B directory, never from the production checkout.
#   bash run_station_probability_nas.sh /pfad/zum/pr344-testordner
# Variants (same run, same seed):
#   STATION_REPLAY_VARIANTS=baseline,no_level_anchor,no_level_offsets,... \
#       bash run_station_probability_nas.sh /pfad/zum/testordner
# Optional frozen case list: STATION_REPLAY_FROZEN=/pfad/frozen.json
# Optional stations (default: the three diagnostic stations, empty = all):
#   STATION_REPLAY_STATIONS=id1,id2 bash run_station_probability_nas.sh ...
set -euo pipefail
umask 077
SCRIPT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/replay_station_probability.py
cd -- "${1:?Aufruf: bash run_station_probability_nas.sh /pfad/zum/pr344-testordner}"
WORK=$PWD
for path in "$WORK/vorher/engine/models.py" "$WORK/nachher/engine/models.py" "$SCRIPT"; do
    if [[ ! -r $path ]]; then
        echo "Fehlt oder nicht lesbar: $path" >&2
        exit 1
    fi
done
VARIANTS=${STATION_REPLAY_VARIANTS:-baseline}
# Variantenliste zuerst prüfen: ein Tippfehler soll keinen Archiv-Export kosten.
VARIANT_ARGS=()
IFS=',' read -r -a variant_names <<< "$VARIANTS"
for name in "${variant_names[@]}"; do
    case "$name" in
        baseline|point_only|no_level_anchor|no_level_offsets|no_block_residuals|no_adaptive_drift|no_drift_floor)
            VARIANT_ARGS+=(--variant "$name") ;;
        *)
            echo "Unbekannte Variante: $name" >&2
            exit 1 ;;
    esac
done
mapfile -t containers < <(docker ps -q \
    -f label=com.docker.compose.project=tankapp-web \
    -f label=com.docker.compose.service=app)
if (( ${#containers[@]} != 1 )); then
    echo 'Es muss genau ein laufender TankApp-App-Container gefunden werden.' >&2
    exit 1
fi
APP=${containers[0]}
IMAGE=$(docker inspect --format '{{.Image}}' "$APP")
INPUT=$(mktemp -d "$WORK/.replay-input.XXXXXX")
trap 'rm -f -- "$INPUT/store.json" "$INPUT/config.json" "$INPUT/replay-e10.csv.gz" "${PARTIAL:-}"; rmdir -- "$INPUT" 2>/dev/null || true' EXIT

# Settings.runtime auflösen, ohne feedback_path/load_store (beide können schreiben).
docker exec -e PYTHONDONTWRITEBYTECODE=1 -w /app "$APP" python3 -c '
import sys
from app.config import Settings
path = Settings.from_env().runtime / "feedback" / "store.json"
try:
    sys.stdout.buffer.write(path.read_bytes())
except OSError as exc:
    sys.exit(f"Feedback-Store nicht lesbar: {exc}")
' > "$INPUT/store.json"
docker exec -e PYTHONDONTWRITEBYTECODE=1 -w /app "$APP" python3 -c '
from dataclasses import asdict
import json
from app.config import Settings, engine_config
print(json.dumps(asdict(engine_config(Settings.from_env()))))
' > "$INPUT/config.json"

# Der Produktions-Replay lädt den eigenen Influx-Export und ergänzt das
# Archiv davor. training/e10.csv.gz ist dafür kein gleichwertiger Ersatz.
# Archive-Cache und Zwischenstände liegen ausschließlich in /tmp.
echo 'Bereite Replay-Export und Archiv-Vorgeschichte vor …' >&2
docker exec -i -e PYTHONDONTWRITEBYTECODE=1 -w /app "$APP" python3 - \
    > "$INPUT/replay-e10.csv.gz" <<'PYTHON'
import sys

# Archiv-/Modul-Logs benutzen print(). stdout ist exklusiv der Gzip-Stream.
gzip_stream = sys.stdout.buffer
sys.stdout = sys.stderr

from dataclasses import replace
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from app.config import Settings, engine_config
from app.replay import load_holdout
from app.replay_job import _with_archive

settings = Settings.from_env()
cfg = engine_config(settings)
path = settings.runtime / "replay" / "history_e10.csv.gz"
if not path.is_file():
    sys.exit(f"Replay-Export fehlt: {path}. Kein Ersatz durch den kurzen Trainings-Export und kein Backfill.")
live = load_holdout(path, fuel="e10")
store = json.loads((settings.runtime / "feedback" / "store.json").read_text(encoding="utf-8-sig"))
entries = [row for row in (store.get("replay") or {}).get("settlements", [])
           if isinstance(row, dict) and row.get("fuel") == "e10" and row.get("replay_origin")]
if not entries:
    sys.exit("Keine historischen E10-Fit-Cutoffs im Replay-Ledger.")
origins = pd.to_datetime([row["replay_origin"] for row in entries], utc=True, format="mixed")
start = min(live.timestamp.min(), origins.min() - pd.Timedelta(days=cfg.train_days + 2))
stop = max(live.timestamp.max(), origins.max()) + pd.Timedelta(days=2)
with TemporaryDirectory(prefix="tankapp-station-replay-") as scratch:
    # Polling, Archiv und explizite KHPV-Datei behalten; nur Cache umleiten.
    scratch_settings = replace(settings, data=Path(scratch),
        khpv_path=settings.khpv_path or settings.runtime / "khpv.json")
    history, quality = _with_archive(scratch_settings, live, fuel="e10", start=start, stop=stop)
    print(f"Replay-Export: {len(live)} Live-Zeilen; Archiv: {len(history) - len(live)} zusätzliche Zeilen", file=sys.stderr)
    if quality.get("error"):
        print(f"Archiv nicht vollständig verfügbar: {quality['error']}", file=sys.stderr)
    with gzip.open(gzip_stream, "wt", encoding="utf-8") as output:
        history.to_csv(output, index=False)
PYTHON
if ! gzip -t "$INPUT/replay-e10.csv.gz"; then
    echo "Rekonstruierter Replay-Export ist kein gültiger Gzip-Stream." >&2
    exit 1
fi

# Stationsauswahl: drei Diagnosestationen als Default, leer = alle Stationen
# des Stores (für den späteren Holdout mit mehr Stationen).
STATIONS=${STATION_REPLAY_STATIONS-d10bd27c9-f134-40d9-8fa0-137b46e30cc9,eed1f8be-6ec6-7eb6-1cf7-688b969574e1,5d73b461-5646-4b7b-a98d-aa866b87fdd3}
STATION_ARGS=()
if [[ -n ${STATIONS//[ ,]/} ]]; then
    IFS=',' read -r -a station_names <<< "$STATIONS"
    for name in "${station_names[@]}"; do
        if [[ -n $name ]]; then
            STATION_ARGS+=(--station "$name")
        fi
    done
fi
FROZEN_ARGS=()
if [[ -n ${STATION_REPLAY_FROZEN:-} ]]; then
    if [[ ! -r $STATION_REPLAY_FROZEN ]]; then
        echo "Eingefrorene Fallliste nicht lesbar: $STATION_REPLAY_FROZEN" >&2
        exit 1
    fi
    FROZEN_ARGS+=(--frozen "$STATION_REPLAY_FROZEN")
fi
# Zielname nach Laufgröße; geschrieben wird zuerst in eine Nebendatei, damit ein
# abgebrochener Lauf keinen halben „Bericht“ hinterlässt.
if (( ${#variant_names[@]} > 1 )); then
    REPORT=$(mktemp -u "$WORK/stations-ablation.XXXXXX.json")
else
    REPORT=$(mktemp -u "$WORK/stations-replay.XXXXXX.json")
fi
PARTIAL=$(mktemp "$WORK/.stations-partial.XXXXXX.json")

# Kein Produktions-Volume: nur Kopien, Quellcode und Preisexport, alle read-only.
docker run --rm --network none --read-only --user "$(id -u):$(id -g)" \
    --env OPENBLAS_NUM_THREADS=1 --env PYTHONDONTWRITEBYTECODE=1 \
    --mount "type=bind,source=$INPUT,target=/inputs,readonly" \
    --mount "type=bind,source=$INPUT/replay-e10.csv.gz,target=/e10.csv.gz,readonly" \
    --mount "type=bind,source=$WORK/vorher,target=/vorher,readonly" \
    --mount "type=bind,source=$WORK/nachher,target=/nachher,readonly" \
    --mount "type=bind,source=$SCRIPT,target=/replay_station_probability.py,readonly" \
    --entrypoint python3 "$IMAGE" /replay_station_probability.py \
    --store /inputs/store.json --config /inputs/config.json --history /e10.csv.gz \
    --pair /vorher /nachher \
    "${VARIANT_ARGS[@]}" ${FROZEN_ARGS[@]+"${FROZEN_ARGS[@]}"} \
    ${STATION_ARGS[@]+"${STATION_ARGS[@]}"} > "$PARTIAL"
mv -f -- "$PARTIAL" "$REPORT"

printf '\nVollständiger Report: %s\n' "$REPORT"
docker run --rm --network none --read-only --user "$(id -u):$(id -g)" \
    --mount "type=bind,source=$REPORT,target=/report.json,readonly" \
    --entrypoint python3 "$IMAGE" -c '
import json
from collections import Counter
with open("/report.json") as file:
    report = json.load(file)
for key in ("cohort_n", "selected_n", "paired_n"):
    print(f"{key}: {report[key]}")
print(json.dumps(report["coverage"], indent=2))
print(json.dumps(report["groups"], indent=2))
print(json.dumps(report.get("parity"), indent=2))
for name, payload in (report.get("ablations") or {}).items():
    print(f"Ablation {name}:")
    print(json.dumps(payload.get("groups", {}), indent=2))
if "frozen_check" in report:
    print(json.dumps({"frozen_check": report["frozen_check"]}, indent=2))
for mode in ("before", "after"):
    errors = Counter(r[mode]["error"] for r in report["cases"] if "error" in r[mode])
    for error, n in errors.items():
        print(f"{mode}: {n}x {error}")
'
