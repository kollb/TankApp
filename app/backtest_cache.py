"""B17: Tages-Cache für den 21-Tage-Backtest je Station.

Warum: Der Backtest ist mit ~86 % der CPU-Zeit der teuerste Teil des
Modell-Laufs — 21 Folds × (1 Fit + 3 Prognosen) je Station. Sein Ergebnis
hängt aber **nicht** vom Zeitpunkt des Laufs ab, sondern nur vom lokalen
Endtag und den Eingabedaten **vor** diesem Endtag: Alle Folds enden an der
letzten lokalen Mitternacht, ihre Trainingsfenster und Wahrheiten liegen
vollständig in der Vergangenheit (`engine/backtest.py::run_backtest`
schneidet die Reihe seit B17 hart am exklusiven Ende ab — vorher wurden die
+3-d/+7-d-Fenster der letzten Folds gegen den *laufenden* Tag bewertet).
Ein zweiter Lauf am selben Tag rechnet also dieselben Zahlen noch einmal.

Schlüssel und Fingerabdruck (P0-Risiko: ein unvollständiger Fingerabdruck
bedeutet falsche publizierte Zahlen — deshalb lieber zu viel als zu wenig):

- Identität der Station (Stadt, UUID, Name, Kraftstoff — alle Felder, die
  im Bericht selbst auftauchen),
- lokaler Endtag (exklusiv) und Anzahl Testtage,
- vollständige Engine-Config (`Config.to_dict()`, also auch Feiertags-
  Subdivs, Entscheidungsstunde, Seed, Bootstrap-Größe …),
- Inhalt der **gesamten backtest-relevanten** Preisreihe bis zum Endtag —
  Index plus Preis, Beobachtungs-/Antwortmasken, Status-Herkunft, Quelle und
  Beobachtungszeit per `pd.util.hash_pandas_object`. Abgeleitete, von Fit und
  Backtest nie gelesene Anzeigespalten (`status`, `available`, Alter) gehören
  seit B19 nicht mehr zum Worker-Transfer oder Fingerabdruck. Jede fachlich
  wirksame Änderung in der Vergangenheit (Archiv-Nachholung, Lückenfüllung,
  Hampel-Ergebnis, Status-Korrektur) kippt ihn,
- Schema-Versionen von Engine und Cache sowie die numpy/pandas-Versionen
  (eine Bibliotheksänderung darf keine alten Zahlen wiederverwenden).

Ablage: je Station **eine** Datei unter ``runtime/engine/backtest-cache/``
(atomar geschrieben, reines JSON, inspizierbar). Ein Treffer setzt
Gleichheit des kompletten Fingerabdrucks voraus; alles andere ist ein
Fehltreffer und wird neu gerechnet und überschrieben. Die Größe des
Verzeichnisses ist damit durch die Zahl der Stationen begrenzt.

Ehrlichkeit: Die Publikation trägt ``backtest_cached`` und
``backtest_computed_at`` — das Alter des Berichts wird ausgewiesen, nicht
verschwiegen.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

# Bei jeder Änderung an Inhalt oder Form des gecachten Payloads anheben.
# Schema 2: Fingerabdruck auf die sechs tatsächlich gelesenen Frame-Spalten
# normiert (B19); bestehende Schema-1-Dateien werden einmal sauber verfehlt.
# Schema 3 (B0, 0.56.0): Payload trägt zusätzlich pit, regime_breaks_in_window,
# ar_shrink, model_kind und shared_draws; Schema-2-Dateien werden einmal
# sauber verfehlt statt ohne diese Felder wiederverwendet.
# Schema 4 (B2): Der Backtest liefert einen zeitlich getrennt geprüften
# PIT-Kandidaten. Modellkern und Shared-Draw-Modus gehören in den
# Fingerabdruck, damit nie eine Kurve einer anderen Verteilung dient.
# Schema 6: Mittagsdiagnose nutzt die tatsächlichen Poll-Zeitpunkte statt
# der Verfügbarkeits-Rasterpunkte; alte Ergebnisse nicht wiederverwenden.
# Schema 7 (0.87.0): Die Bootstrap-Pfade tragen die horizontabhängige
# Niveau-Drift-Unsicherheit (`market_drift.level_drift_sigma_eur`). Die
# Verteilung und damit PICP95/sharpness/WIS ändern sich, ohne dass Kern,
# Config oder Fingerabdruck-Spalten anders wären — ein Schema-6-Bericht wäre
# eine Kurve aus einem anderen Verteilungsvertrag und wird deshalb verfehlt.
# Schema 8 (0.90.0, B1): Fold-Inkremental-Cache unter ``folds/`` plus der
# exakte Scoring-Zuschnitt (``scoring_end``) im Fold-Fingerabdruck — nur
# Folds, deren gesamtes Bewertungsfenster schon in der Vergangenheit lag,
# werden am Folgetag wiederverwendet. Schema-7-Dateien (nur ganzer Bericht)
# werden einmal sauber verfehlt; die Tages-Cache-Dateien ebenso, weil deren
# Header dieselbe Konstante trägt.
# Schema 9 (0.92.0): Stufenbereinigte Tagesniveau-Offsets ändern die Pfade,
# die Kandidaten-Abnahme trägt ``failed_quantiles`` und Holdout-Brier.
# Schema 10 (0.92.0): Der Fit gleicht das Niveau an Steuerkanten an, die
# Abnahme verlangt einen belegten Holdout-Gewinn.
# Schema 11 (0.92.1): Die Angleichung wartet, bis der Schritt steht, und die
# Abnahme verlangt mindestens 90 % Abdeckung.
# Schema 12: Konstante Trainingspreise ohne künstliche Streuung und
# Mittagsdiagnose mit Polling-Toleranz.
# Schema 13 (0.92.5, B56): Rampenbereinigte Tagesniveau-Offsets an
# deklarierten Steuerkanten ändern die Pfade,
# ohne dass Kern, Config oder Fingerabdruck-Spalten anders wären —
# ein Schema-12-Bericht gehört zu einem anderen Verteilungsvertrag
# und wird deshalb verfehlt (keine alten Cache-Artefakte).
CACHE_SCHEMA_VERSION = 13

# Dieselben Spalten gehen als schlanke initargs in den Modell-Pool. Sie sind
# vollständig für fit() + run_backtest(); die übrigen PriceSeries-Spalten sind
# daraus abgeleitete Anzeige-/Diagnosewerte und werden dort nie gelesen.
# ``price_raw`` (M2) zählt dazu *nicht*: fit() liest die vor-Hampel-Preise für
# den 12-Uhr-Regel-Zähler, also sind sie Backtest-Wahrheit und gehören in den
# Fingerabdruck.
BACKTEST_FRAME_COLUMNS = (
    "price",
    "price_raw",
    "observed",
    "response_observed",
    "status_known",
    "source",
    "observed_at",
)

# Felder aus dem Backtest-Bericht, die der Modell-Lauf je Station braucht
# (siehe app/model_jobs.py::_run und app/refresh.py).
PAYLOAD_KEYS = (
    "metrics",
    "decision_rows",
    "decision_hour",
    "rolling_picp_7d",
    "horizons",
    # H5: DST-Ausweisung des Prüfzeitraums (Tage, Lücken, Grund) gehört zur
    # Bewertung und muss den Cache überleben.
    "dst",
    # B0: PIT-Histogramme (eigene Station), Regime-Kanten im Fenster,
    # AR(2)-Stauchungen über die Folds und das gemessene Punktmodell.
    "pit",
    "regime_breaks_in_window",
    "ar_shrink",
    "model_kind",
    "shared_draws",
    "day_pair",
    "calibration_candidate",
)


def _sha256(*parts: bytes) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
        digest.update(b"\x00")
    return digest.hexdigest()


def series_digest(frame) -> str:
    """Hash der fachlich gelesenen Preisreihe (Index + Spalten, dtype-sensitiv)."""
    import pandas as pd

    relevant = frame.loc[:, BACKTEST_FRAME_COLUMNS]
    hashed = pd.util.hash_pandas_object(relevant, index=True).to_numpy()
    columns = json.dumps(
        [(str(name), str(dtype)) for name, dtype in relevant.dtypes.items()]
    )
    return _sha256(
        columns.encode("utf-8"),
        str(len(frame)).encode("ascii"),
        hashed.tobytes(),
    )


def fingerprint(
    item,
    cfg,
    end_local,
    days: int,
    *,
    model_kind: str = "harmonic_ar2",
    shared_draws: bool = True,
    day_pair: bool = True,
) -> str:
    """Fingerabdruck aller Eingaben, von denen der Bericht abhängt.

    ``item`` muss bereits auf ``end_local`` zugeschnitten sein
    (`engine.backtest.truncate_series`) — genau die Reihe, die
    ``run_backtest`` liest.
    """
    import numpy as np
    import pandas as pd
    from engine.models import SCHEMA_VERSION

    header = {
        "cache_schema": CACHE_SCHEMA_VERSION,
        "engine_schema": SCHEMA_VERSION,
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "identity": item.identity(),
        "end_local": end_local.isoformat(),
        "days": int(days),
        "config": cfg.to_dict(),
        "model_kind": str(model_kind),
        "shared_draws": bool(shared_draws),
        "day_pair": bool(day_pair),
    }
    return _sha256(
        json.dumps(header, sort_keys=True, ensure_ascii=False, default=str).encode(
            "utf-8"
        ),
        series_digest(item.frame).encode("ascii"),
    )


def cache_path(directory: Path, item) -> Path:
    """Eine Datei je (Stadt, Station, Kraftstoff); Name ohne Sonderzeichen."""
    key = _sha256(
        json.dumps(
            [item.city, item.station_id, str(item.fuel).lower()], ensure_ascii=False
        ).encode("utf-8")
    )[:24]
    return Path(directory) / f"{str(item.fuel).lower()}-{key}.json"


def load(directory: Path, item, expected_fingerprint: str) -> dict[str, Any] | None:
    """Gecachter Payload bei exakt gleichem Fingerabdruck, sonst None."""
    path = cache_path(directory, item)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("fingerprint") != expected_fingerprint:
        return None
    payload = raw.get("payload")
    if not isinstance(payload, dict) or not all(key in payload for key in PAYLOAD_KEYS):
        return None
    return {
        "payload": payload,
        "computed_at": raw.get("computed_at"),
        "end_local": raw.get("end_local"),
    }


def store(
    directory: Path,
    item,
    fingerprint_value: str,
    end_local,
    days: int,
    payload: dict[str, Any],
    computed_at: str | None = None,
) -> str:
    """Schreibt den Payload atomar; gibt ``computed_at`` (ISO, UTC) zurück."""
    from engine.storage import json_safe, write_json

    stamp = computed_at or dt.datetime.now(dt.timezone.utc).isoformat(
        timespec="seconds"
    )
    write_json(
        cache_path(directory, item),
        {
            "cache_schema": CACHE_SCHEMA_VERSION,
            "fingerprint": fingerprint_value,
            "computed_at": stamp,
            "end_local": end_local.isoformat(),
            "days": int(days),
            **item.identity(),
            "payload": json_safe({key: payload.get(key) for key in PAYLOAD_KEYS}),
        },
    )
    return stamp


# --- B1 (0.90.0): Fold-Inkremental-Cache ---------------------------------
#
# Der Tages-Cache invalidiert bei jedem neuen Endtag den kompletten
# 21-Fold-Bericht, obwohl 20 der 21 Fold-Ursprünge am Folgetag unverändert
# sind. Der Fold-Cache speichert je Fold (Fit + Entscheidungszeile +
# bewertete Zeilen beider Horizonte) und rechnet am Folgetag nur noch die
# Folds neu, deren Bewertungsfenster noch nicht vollständig in der
# Vergangenheit liegt — die letzten acht Tage (``origin + 192h`` liegt
# hinter dem alten Ende) werden automatisch neu gerechnet, sobald ein Tag
# hinzukommt. Jeder Eintrag trägt seinen eigenen Fingerabdruck; was sich an
# der Vergangenheit ändert, kippt genau die betroffenen Folds.
#
# Ablage: eine Datei je Station/Kraftstoff unter ``folds/``, Innenschlüssel
# ist der Fold-Ursprung. Dadurch bleibt die Verzeichnisgröße durch die
# Zahl der Stationen begrenzt (wie der Tages-Cache), und ``origin`` muss
# den Pfad nicht beeinflussen.

FOLD_CACHE_SUBDIR = "folds"
# 168-h-Horizont + 24-h-Zielfenster: Erst ab ``origin + 192h`` ist das
# gesamte Bewertungsfenster eines Folds (Tagesfenster, +3-d und +7-d
# Fenster) in der Vergangenheit. Aufgerundet wird mit dem echten Ende
# (``min(end, origin + FOLD_HORIZON_SPAN)``) — der Zuschnitt allein sorgt
# dafür, dass die letzten acht Tage nie wiederverwendet werden.
FOLD_HORIZON_SPAN = dt.timedelta(hours=192)

# Alle Schlüssel, die ein Fold-Eintrag tragen muss; fehlt einer, gilt der
# Eintrag als unbrauchbar und der Fold wird neu gerechnet.
FOLD_PAYLOAD_KEYS = (
    "fold",
    "decision_rows",
    "decision_skipped",
    "predictions",
    "predictions_dtypes",
    "horizon_predictions",
    "horizon_predictions_dtypes",
    "horizon_folds",
)


def fold_fingerprint(
    item,
    cfg,
    origin,
    scoring_end,
    *,
    model_kind: str,
    shared_draws: bool,
    day_pair: bool,
) -> str:
    """Fingerabdruck eines einzelnen Folds.

    Kopf wie :func:`fingerprint`, aber je Fold: ``origin`` und der
    Bewertungs-Abschnitt ``scoring_end`` (``min(end, origin + 192h)``).
    Zwei Reihen-Digests: der Fit sieht ausschließlich Daten **vor**
    ``origin``, die Bewertung zusätzlich das Fenster bis ``scoring_end``.
    Eine Änderung in der Vergangenheit kippt damit genau die Folds, die
    sie gelesen haben; eine Änderung nach ``scoring_end`` einen alten Fold
    nie.
    """
    import numpy as np
    import pandas as pd
    from engine.models import SCHEMA_VERSION

    header = {
        "cache_schema": CACHE_SCHEMA_VERSION,
        "engine_schema": SCHEMA_VERSION,
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "identity": item.identity(),
        "origin": origin.isoformat(),
        "scoring_end": scoring_end.isoformat(),
        "config": cfg.to_dict(),
        "model_kind": str(model_kind),
        "shared_draws": bool(shared_draws),
        "day_pair": bool(day_pair),
    }
    frame = item.frame
    fit_digest = series_digest(frame.loc[frame.index < origin])
    score_digest = series_digest(frame.loc[frame.index < scoring_end])
    return _sha256(
        json.dumps(header, sort_keys=True, ensure_ascii=False, default=str).encode(
            "utf-8"
        ),
        fit_digest.encode("ascii"),
        score_digest.encode("ascii"),
    )


def fold_cache_path(directory: Path, item, origin=None) -> Path:
    """Eine Datei je (Stadt, Station, Kraftstoff) unter ``folds/``.

    ``origin`` ist bewusst nicht Teil des Pfads: alle Folds einer Station
    liegen in derselben Datei (Innenschlüssel ``origin``), sonst wüchse das
    Verzeichnis mit der Zahl der Folds statt mit der der Stationen.
    """
    del origin
    key = _sha256(
        json.dumps(
            [item.city, item.station_id, str(item.fuel).lower()], ensure_ascii=False
        ).encode("utf-8")
    )[:24]
    return Path(directory) / FOLD_CACHE_SUBDIR / f"{str(item.fuel).lower()}-{key}.json"


def _origin_key(origin) -> str:
    return origin.isoformat() if hasattr(origin, "isoformat") else str(origin)


def _read_fold_file(path: Path) -> dict[str, Any] | None:
    """Dateiinhalt bei passendem Schema, sonst None (fehlt/defekt/alt)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("cache_schema") != CACHE_SCHEMA_VERSION:
        return None
    folds = raw.get("folds")
    if not isinstance(folds, dict):
        return None
    return {"cache_schema": CACHE_SCHEMA_VERSION, "folds": folds}


def _write_fold_file(path: Path, folds: dict[str, Any]) -> None:
    """Speichert die Folds einer Station kompakt und atomar."""
    from engine.storage import write_json

    write_json(
        path,
        {"cache_schema": CACHE_SCHEMA_VERSION, "folds": folds},
        indent=None,
    )


def _payload_if_match(entry: Any, expected_fingerprint: str) -> dict | None:
    """Payload eines Fold-Eintrags bei exaktem Fingerabdruck und Vollständigkeit."""
    if not isinstance(entry, dict) or entry.get("fingerprint") != expected_fingerprint:
        return None
    payload = entry.get("payload")
    if not isinstance(payload, dict) or not all(
        key in payload for key in FOLD_PAYLOAD_KEYS
    ):
        return None
    if not isinstance(payload.get("fold"), dict):
        return None
    if not isinstance(payload.get("decision_rows"), list):
        return None
    if not isinstance(payload.get("decision_skipped"), int):
        return None
    if not isinstance(payload.get("predictions"), list):
        return None
    if not isinstance(payload.get("predictions_dtypes"), dict):
        return None
    if not isinstance(payload.get("horizon_predictions"), dict):
        return None
    if not isinstance(payload.get("horizon_predictions_dtypes"), dict):
        return None
    if not isinstance(payload.get("horizon_folds"), dict):
        return None
    return payload


def load_fold(directory: Path, item, origin, expected_fingerprint: str) -> dict | None:
    """Gecachter Fold bei exakt gleichem Fingerabdruck, sonst None."""
    raw = _read_fold_file(fold_cache_path(directory, item, origin))
    if raw is None:
        return None
    entry = raw["folds"].get(_origin_key(origin))
    return _payload_if_match(entry, expected_fingerprint)


def store_fold(
    directory: Path,
    item,
    origin,
    fingerprint_value: str,
    payload: dict[str, Any],
    computed_at: str | None = None,
) -> str:
    """Hängt einen Fold an die Stationsdatei (bestehende Folds bleiben liegen).

    Nur ein Eintrag je ``origin`` wird ersetzt; andere Folds derselben
    Station werden nicht angefasst. Rückgabe: ``computed_at`` (ISO, UTC).
    """
    stamp = computed_at or dt.datetime.now(dt.timezone.utc).isoformat(
        timespec="seconds"
    )
    path = fold_cache_path(directory, item, origin)
    raw = _read_fold_file(path)
    folds = raw["folds"] if raw is not None else {}
    folds[_origin_key(origin)] = {
        "fingerprint": fingerprint_value,
        "computed_at": stamp,
        "payload": payload,
    }
    _write_fold_file(path, folds)
    return stamp


class FoldStore:
    """Duck-Typ für ``engine.backtest.run_backtest(fold_cache=...)``.

    ``get(origin)`` / ``put(origin, payload)`` sind der Vertrag aus dem
    Plan; ``accepts(item)`` schützt davor, dass ein Store einer Station
    Folds einer anderen Serie liest oder schreibt (die Ablage ist je
    Station). Die Datei wird einmal geladen und im Speicher gehalten —
    21 ``get``-Aufrufe pro Lauf lesen sie dadurch nur ein Mal.

    ``end`` ist das exklusive Ende des Laufs, für den der Store gebaut
    wird: ``scoring_end = min(end, origin + FOLD_HORIZON_SPAN)``. Ein
    Store und der zugehörige ``run_backtest``-Aufruf müssen dasselbe
    ``until`` verwenden, sonst verfehlen alle Fingerabdrücke (langsamer,
    aber falsch wird nichts).
    """

    def __init__(
        self,
        directory: Path,
        item,
        cfg,
        *,
        end,
        model_kind: str,
        shared_draws: bool,
        day_pair: bool,
    ) -> None:
        self.directory = Path(directory)
        self.item = item
        self.cfg = cfg
        self.end = end
        self.model_kind = str(model_kind)
        self.shared_draws = bool(shared_draws)
        self.day_pair = bool(day_pair)
        self._folds: dict[str, Any] | None = None

    def accepts(self, item) -> bool:
        """Nur dieselbe Station (Stadt, UUID, Name, Kraftstoff)."""
        return item.identity() == self.item.identity()

    def _scoring_end(self, origin):
        return min(self.end, origin + FOLD_HORIZON_SPAN)

    def _folds_map(self) -> dict[str, Any]:
        if self._folds is None:
            raw = _read_fold_file(fold_cache_path(self.directory, self.item, None))
            self._folds = raw["folds"] if raw is not None else {}
        return self._folds

    def _fingerprint(self, origin) -> str:
        return fold_fingerprint(
            self.item,
            self.cfg,
            origin,
            self._scoring_end(origin),
            model_kind=self.model_kind,
            shared_draws=self.shared_draws,
            day_pair=self.day_pair,
        )

    def get(self, origin) -> dict | None:
        entry = self._folds_map().get(_origin_key(origin))
        return _payload_if_match(entry, self._fingerprint(origin))

    def put(self, origin, payload: dict[str, Any]) -> None:
        stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        self._folds_map()[_origin_key(origin)] = {
            "fingerprint": self._fingerprint(origin),
            "computed_at": stamp,
            "payload": payload,
        }
        _write_fold_file(
            fold_cache_path(self.directory, self.item, origin), self._folds
        )
