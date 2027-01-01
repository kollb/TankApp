export interface ReliabilityBinView {
  range: string;
  predicted: number | null;
  observed: number | null;
  count: number;
}

/** Unter dieser Stichprobe werden die Bins zu Quartilen zusammengefasst. */
export const CALIBRATION_QUARTILE_BELOW = 40;
/** Unter dieser Stichprobe gilt die Kurve als vorläufig (Hinweis im Chart). */
export const CALIBRATION_PROVISIONAL_BELOW = 30;

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function probabilityRange(low: number, high: number): string {
  const format = (value: number) => value.toLocaleString("de-DE", {
    minimumFractionDigits: 1,
    maximumFractionDigits: 2,
  });
  return `${format(low)}–${format(high)}`;
}

/** Map the API's gate reliability-bin schema to accessible chart labels. */
export function reliabilityBinView(bin: Record<string, unknown>, index: number): ReliabilityBinView {
  const low = finiteNumber(bin.lo);
  const high = finiteNumber(bin.hi);
  return {
    range: low != null && high != null
      ? probabilityRange(low, high)
      : String(bin.range ?? bin.bin ?? index + 1),
    predicted:
      finiteNumber(bin.p) ??
      finiteNumber(bin.mean_p) ??
      finiteNumber(bin.p_mean) ??
      finiteNumber(bin.avg_p) ??
      finiteNumber(bin.pred_mean) ??
      finiteNumber(bin.predicted),
    observed:
      finiteNumber(bin.rate) ??
      finiteNumber(bin.empirical_hit_rate) ??
      finiteNumber(bin.win_rate) ??
      finiteNumber(bin.observed) ??
      finiteNumber(bin.actual),
    count: finiteNumber(bin.n) ?? finiteNumber(bin.count) ?? 0,
  };
}

export interface CalibrationAggregate {
  /** Angezeigte Bins: 10-%-Raster oder 4 Quartile. */
  views: ReliabilityBinView[];
  /** Summe der Beobachtungen über alle Bins. */
  totalN: number;
  /** `true`, wenn zu Quartilen zusammengefasst wurde. */
  quartile: boolean;
  /** `true`, wenn die Kurve als vorläufig gekennzeichnet wird (`totalN < 30`). */
  provisional: boolean;
  /** Hinweiszeile unter dem Diagramm — `null`, sobald die Stichprobe trägt. */
  note: string | null;
}

const QUARTILE_RANGES = ["0–25 %", "25–50 %", "50–75 %", "75–100 %"];

/**
 * Adaptive Bin-Breite der Kalibrierung.
 *
 * Befund (n = 13): In zehn 10-%-Bins lagen je 0, 1 oder 2 Beobachtungen, die
 * gemessene Trefferquote sprang zwischen 0 % und 100 % — ein Kamm, der wie ein
 * Fehler aussah. Unter 40 Beobachtungen werden die Bins deshalb zu vier
 * Quartilen zusammengefasst (stichprobengewichtet, kein Verwerfen), ab 40
 * bleibt das 10-%-Raster. Jeder Balken trägt seine Stichprobe (`n=`), und
 * unter 30 Beobachtungen sagt die Unterzeile, dass die Kurve noch wandert.
 *
 * Wichtig für den echten Vertrag: `feedback._reliability_bins` **überspringt
 * leere Bins**. Bei n = 13 kommen also 4–6 Bins an, nicht zehn — die
 * Zuordnung zum Quartil läuft deshalb über die Wahrscheinlichkeitsposition
 * (`lo`/`hi`, sonst der Bin-Text), nie über den Array-Index.
 *
 * Zugeordnet wird ein Bin **ganz** (kein Aufteilen von Stichproben): Der
 * Server schickt feste 0,1-Bins, deshalb kann höchstens der Grenzbin
 * (0,2–0,3 bzw. 0,5–0,6) eine Quartilsgrenze berühren. Eine ehrliche
 * Näherung mit sichtbarer Fallzahl ist besser als eine Zerlegung, die
 * `n = 3,6` behauptet.
 */

/** Mittelpunkt eines Bins in [0, 1] — Grundlage der Quartil-Zuordnung. */
function binCenter(bin: Record<string, unknown>, index: number, total: number): number | null {
  const low = finiteNumber(bin.lo);
  const high = finiteNumber(bin.hi);
  if (low != null && high != null) return (low + high) / 2;
  const label = String(bin.range ?? bin.bin ?? "");
  const numbers = label.match(/\d+(?:[.,]\d+)?/g);
  if (numbers && numbers.length >= 2) {
    const first = Number(numbers[0].replace(",", "."));
    const second = Number(numbers[1].replace(",", "."));
    if (Number.isFinite(first) && Number.isFinite(second) && second >= first) {
      const avg = (first + second) / 2;
      return label.includes("%") || first > 1 || second > 1 ? avg / 100 : avg;
    }
  }
  // Ohne Positionsangabe bleibt nur das Raster: gleichmäßige Verteilung.
  return total > 0 ? (index + 0.5) / total : null;
}

function averageOf(views: ReliabilityBinView[]): ReliabilityBinView | null {
  let predictedWeighted = 0;
  let observedWeighted = 0;
  let predictedWeight = 0;
  let count = 0;
  for (const view of views) {
    const n = view.count > 0 ? view.count : 0;
    count += n;
    if (view.predicted != null && n > 0) {
      predictedWeighted += view.predicted * n;
      predictedWeight += n;
    }
    if (view.observed != null && n > 0) observedWeighted += view.observed * n;
  }
  if (count === 0) return null;
  return {
    range: "",
    predicted: predictedWeight > 0 ? predictedWeighted / predictedWeight : null,
    observed: count > 0 ? observedWeighted / count : null,
    count,
  };
}

export function calibrationBins(
  bins: Array<Record<string, unknown>>,
): CalibrationAggregate {
  const views = bins.map((bin, index) => reliabilityBinView(bin, index));
  const totalN = views.reduce((sum, view) => sum + (view.count > 0 ? view.count : 0), 0);
  const provisional = totalN > 0 && totalN < CALIBRATION_PROVISIONAL_BELOW;
  const note =
    totalN > 0 && totalN < CALIBRATION_PROVISIONAL_BELOW
      ? `Vorläufige Kurve (n=${totalN}) — stabilisiert sich ab ca. 30–50 Tagen.`
      : null;
  if (totalN >= CALIBRATION_QUARTILE_BELOW) {
    return { views, totalN, quartile: false, provisional, note };
  }
  const centers = bins.map((bin, index) => binCenter(bin, index, bins.length));
  if (centers.some((center) => center == null)) {
    // Ohne Positionsangabe wird nicht geraten: Dann bleiben die echten Bins
    // stehen (kein erfundenes Quartil, keine verschobene Zuordnung).
    return { views, totalN, quartile: false, provisional, note };
  }
  const groups: ReliabilityBinView[][] = [[], [], [], []];
  views.forEach((view, index) => {
    const center = Math.min(0.999_999, Math.max(0, centers[index] as number));
    groups[Math.floor(center * 4)].push(view);
  });
  const quarters: ReliabilityBinView[] = groups.map((group, index) => {
    const averaged = averageOf(group);
    return {
      // Leere Quartile bleiben sichtbar: die Achse zeigt die ganze Skala.
      range: QUARTILE_RANGES[index],
      predicted: averaged?.predicted ?? null,
      observed: averaged?.observed ?? null,
      count: averaged?.count ?? 0,
    };
  });
  return { views: quarters, totalN, quartile: true, provisional, note };
}

/** Datenlabel über jedem Balken: Wert und Stichprobe (`67 % (n=3)`). */
export function calibrationBarLabel(view: ReliabilityBinView): string {
  if (view.observed == null) return "";
  const rounded = Math.round(view.observed * 1000) / 10;
  const pct = Number.isInteger(rounded) ? String(rounded) : `${rounded}`.replace(".", ",");
  return `${pct} % (n=${view.count})`;
}

/** Vertragskohorte, für die das Gate zählt (AP4: nachvollziehbar benannt). */
export const COHORT_LABEL = "e10 · raw · decision-v2-sliding-60m";

/** M7-Schwelle: ab n Tagen gilt die Kalibrierung als aussagekräftig. */
export const GATE_TARGET_N = 100;
/** Frühester sinnvoller Wechsel: ab dieser Stichprobe ist die Kurve grob belastbar. */
export const GATE_EARLY_N = 30;

const VOID_REASON_TEXT: Record<string, string> = {
  no_advice:
    "Keine Empfehlung ausgespielt (Gate gesperrt oder reine Beobachtung) — nichts, was gegen einen Preis abrechenbar wäre.",
  gray_zone:
    "Keine Live-Empfehlung: Preislage unentschieden (40–60 %). Im Schatten gegen den echten Preis geprüft.",
  no_emit_price: "Zum Ausspielzeitpunkt fehlte ein Stationspreis als Anker.",
  legacy_no_window:
    "Altbestand ohne ISO-Zeitfenster — das Fenster lässt sich nicht rekonstruieren.",
  beyond_series_range:
    "Zeitfenster liegt mehr als 168 h zurück; die Preisserie reicht dafür nicht.",
  no_alt_station:
    "Empfehlung „woanders tanken“ ohne benannte Alternativstation.",
  no_station: "Snapshot ohne Stationszuordnung.",
  no_city: "Snapshot ohne Stadt — Abrechnung gegen eine geratene Stadt wäre falsch.",
  no_realized_price:
    "Für das Fenster kam auch nach der Karenz kein realisierter Preis an (Lücke/Station zu).",
  unknown: "Altbestand ohne Grund — bleibt bewusst unter „unknown“ statt zu fehlen.",
};

export interface VoidReasonView {
  reason: string;
  count: number;
  text: string;
}

/** Void-Gründe absteigend nach Häufigkeit, mit lesbarer Erklärung. */
export function voidReasonViews(counts: Record<string, unknown> | undefined): VoidReasonView[] {
  if (!counts || typeof counts !== "object") return [];
  const rows: VoidReasonView[] = [];
  for (const [reason, raw] of Object.entries(counts)) {
    const count = typeof raw === "number" && Number.isFinite(raw) ? raw : 0;
    rows.push({ reason, count, text: VOID_REASON_TEXT[reason] ?? "Grund ohne hinterlegte Erklärung." });
  }
  return rows
    .filter((row) => row.count > 0)
    .sort((a, b) => b.count - a.count || a.reason.localeCompare(b.reason));
}

/** Reichen so viele Grauzonenfälle für eine Aussage? Darunter nur der Zähler. */
const SHADOW_MIN_N = 30;

/**
 * Schattenwertung der Grauzone: Hätte Warten so oft gelohnt wie vorhergesagt?
 * `null` ohne Zähler (Altbestand). Keine Empfehlung, zählt nicht zum Gate.
 */
export function grayZoneShadowText(block: Record<string, unknown> | null | undefined): string | null {
  const finite = (value: unknown): number | null =>
    typeof value === "number" && Number.isFinite(value) ? value : null;
  const n = finite(block?.n);
  if (n == null) return null;
  const unscored = finite(block?.unscored) ?? 0;
  const open = unscored > 0 ? ` · ${unscored} ohne Preis im Fenster` : "";
  if (n === 0) return unscored > 0 ? `Noch kein Fall geprüft${open}` : "Noch kein Fall";
  const meanP = finite(block?.mean_p);
  const rate = finite(block?.wait_paid_rate);
  const compare =
    meanP != null && rate != null
      ? ` · vorhergesagt ${Math.round(meanP * 100)} %, eingetroffen ${Math.round(rate * 100)} %`
      : "";
  const early = n < SHADOW_MIN_N ? " · noch zu wenige Fälle" : "";
  return `${n} ${n === 1 ? "Fall" : "Fälle"} geprüft${compare}${early}${open}`;
}

/** Kurzlabel je `decline_code` (Phase 0, Ledger-Schema 8) — keine rohen Codes in der Kachel. */
const NO_ADVICE_CAUSE_LABEL: Record<string, string> = {
  quality_gate: "Güte-Gate rot",
  no_anchor: "kein Ankerpreis",
  no_forecast: "keine Prognose",
  no_window: "kein Fenster vor Tankschluss",
  gray_zone: "Grauzone",
  unknown: "Altbestand ohne Ursache",
};

export interface NoAdviceCauseView {
  code: string;
  count: number;
  label: string;
}

/** `no_advice` nach Ursache, absteigend nach Häufigkeit; Nullen fallen weg. */
export function noAdviceCauseViews(counts: Record<string, unknown> | undefined): NoAdviceCauseView[] {
  if (!counts || typeof counts !== "object") return [];
  const rows: NoAdviceCauseView[] = [];
  for (const [code, raw] of Object.entries(counts)) {
    const count = typeof raw === "number" && Number.isFinite(raw) ? raw : 0;
    rows.push({ code, count, label: NO_ADVICE_CAUSE_LABEL[code] ?? code });
  }
  return rows
    .filter((row) => row.count > 0)
    .sort((a, b) => b.count - a.count || a.code.localeCompare(b.code));
}

/**
 * Eine Zeile „Ursachen: Güte-Gate rot 5 · keine Prognose 2“ für die
 * `no_advice`-Zeile der Void-Liste; `null`, wenn der Ledger (noch) keine
 * Aufschlüsselung trägt — dann bleibt die Zeile wie vor Schema 8.
 */
export function noAdviceCauseLine(counts: Record<string, unknown> | undefined): string | null {
  const rows = noAdviceCauseViews(counts);
  if (rows.length === 0) return null;
  return `Ursachen: ${rows.map((row) => `${row.label} ${row.count}`).join(" · ")}`;
}

export interface GateCountdown {
  /** Bereits gezählte Empfehlungen der aktiven Kohorte; `null` bei fehlendem Zähler. */
  n: number | null;
  target: number;
  /** Geschätzte Resttage bis zum Ziel (`null`, sobald das Ziel erreicht ist oder die Rate fehlt). */
  daysRemaining: number | null;
  /** Einordnung des Gate-Stands ohne eine zeitliche Freigabe zu versprechen. */
  text: string;
  /** `true`, sobald das Gate die Stichprobe erreicht hat. */
  complete: boolean;
  /** Erklärung bei n = 0 zur Transparenz im Labor. */
  explanation?: string | null;
}

/**
 * Resttage bis zum Stichprobenziel aus dem Ledger — nicht aus der Kalenderzeit.
 * Bei erreichter Stichprobe endet die Tagesprognose: Die Statistik kann noch
 * offen sein und dafür gibt es kein seriöses Datum.
 */
export function gateCountdown(input: {
  n: number | null;
  target?: number | null;
  estimatedDaysRemaining?: number | null;
  noAdviceCount?: number | null;
  /** Statistische Freigabe (`release_ready`), nicht die operative Empfehlung. */
  releaseReady?: boolean | null;
}): GateCountdown {
  const target =
    input.target != null && Number.isFinite(input.target) && input.target > 0
      ? Math.max(1, Math.round(input.target))
      : GATE_TARGET_N;
  if (input.n == null || !Number.isFinite(input.n) || input.n < 0) {
    const text = input.releaseReady === true
      ? "Statistik freigegeben — Stichprobenstand nicht verfügbar."
      : "Stichprobenstand nicht verfügbar — keine Tagesprognose.";
    return { n: null, target, daysRemaining: null, text, complete: false };
  }
  const n = Math.max(0, Math.round(input.n));
  const complete = n >= target;
  const estimate = input.estimatedDaysRemaining;
  const days =
    complete
      ? null
      : estimate != null && Number.isFinite(estimate) && estimate > 0
        ? Math.max(1, Math.round(estimate))
        : null;
  const parts: string[] = [];
  if (complete) {
    parts.push(input.releaseReady === true
      ? `Statistik freigegeben · Stichprobe erreicht (${n} / ${target})`
      : input.releaseReady === false
        ? `Statistik offen — keine Tagesprognose (${n} / ${target} erreicht)`
        : `Stichprobe erreicht (${n} / ${target}) — Freigabestatus nicht verfügbar; keine Tagesprognose`);
  } else {
    parts.push(`${n} / ${target} Empfehlungen gezählt`);
    parts.push(
      days != null
        ? `Hochrechnung: ~${days} Tage bei gleichbleibender Rate`
        : "Keine belastbare Tagesprognose",
    );
    if (n >= GATE_EARLY_N) {
      parts.push(
        `ab n ≥ ${GATE_EARLY_N} ist die Kurve grob belastbar — volle Prüfung ab n = ${target}`,
      );
    } else {
      parts.push(`frühe Einschätzung ab n ≥ ${GATE_EARLY_N}, Prüfung ab n = ${target}`);
    }
  }

  const res: GateCountdown = { n, target, daysRemaining: days, text: parts.join(" · "), complete };
  if (n === 0 && input.noAdviceCount != null) {
    res.explanation =
      input.noAdviceCount > 0
        ? `Aktuell wurden ${input.noAdviceCount} Prüfzeitpunkte als „Keine Empfehlung“ (Ersparnis unter Schwelle / vor 12-Uhr-Regel) gewertet. Gezählt werden nur Tage mit aktiver Kauf- oder Warte-Empfehlung.`
        : "Aktuell wurden Prüfzeitpunkte als „Keine Empfehlung“ (Ersparnis unter Schwelle / vor 12-Uhr-Regel) gewertet. Gezählt werden nur Tage mit aktiver Kauf- oder Warte-Empfehlung.";
  }
  return res;
}

/**
 * Warum 77,8 % PICP im `raw`-Modus normal ist.
 *
 * ``raw`` heißt: Die Intervalle stammen direkt aus der Modellverteilung, das
 * Isotonic-/Conformal-Gate darf sie noch nicht weiten. Die nominelle
 * 95-%-Abdeckung wird deshalb systematisch verfehlt, bis die Kalibrierung
 * öffnet — ein Befund über den Modus, kein Fehler der Prognose.
 */
export function picpExplanation(picpPct: number | null | undefined, rawMode: boolean): string | null {
  if (picpPct == null || !Number.isFinite(picpPct)) return null;
  const shown = `${picpPct.toLocaleString("de-DE", { maximumFractionDigits: 1 })} %`;
  if (!rawMode) {
    return `PICP ${shown} gemessen — Ziel ≥ 90 % der Tagesminima im 95-%-Band.`;
  }
  return (
    `PICP ${shown}: Im Roh-Modus (raw) wird das 95-%-Band nicht geweitet — ` +
    "das Conformal-Gate greift erst nach der Kalibrierung. Unter 90 % ist hier " +
    "der erwartete Zustand, kein Prognosefehler."
  );
}

/** Text für „letzter Lauf“ eines Jobs (Settlement/Kalibrierung). */
export function jobRunLine(job: { last_success_at?: string | null; finished_at?: string | null; state?: string; error_detail?: string | null } | undefined): string {
  if (!job) return "Kein Job-Lauf protokolliert";
  const stamp = job.last_success_at ?? job.finished_at ?? null;
  const error = job.error_detail ? ` · letzter Fehler: ${job.error_detail}` : "";
  if (!stamp) {
    if (!job.state) return "Kein Job-Lauf protokolliert";
    return `Noch kein erfolgreicher Lauf (${job.state})${error}`;
  }
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(stamp)) / 60000));
  const age = minutes < 90 ? `${minutes} min` : `${Math.round(minutes / 60)} h`;
  return `Letzter erfolgreicher Lauf: vor ${age}${error}`;
}

/**
 * Stufenbezeichnung im Klartext. Die vorläufige Stufe nennt ihren Nenner und
 * ihre Vorläufigkeit im selben Satz — „Aktiv“ allein wäre eine Vollfreigabe.
 */
export function gateStageLabel(
  stage: unknown,
  n: number | null,
  target: number = GATE_TARGET_N,
): string {
  const count = Math.max(0, Math.round(n ?? 0));
  if (stage === "calibrated") return "Aktiv (voll kalibriert)";
  if (stage === "calibrated_early") {
    return `Aktiv (vorläufig kalibriert · n=${count}/${target})`;
  }
  // Zähler reicht, Urteil fehlt: „Sammeln läuft (n=36/30)“ wäre falsch.
  if (count >= GATE_EARLY_N) return `Kalibrierung ausstehend (n=${count})`;
  return `Sammeln läuft (n=${count}/${GATE_EARLY_N})`;
}

/**
 * 0.95.0 Entkopplung: Der Entscheidungs-Modus steckt als Suffix in der
 * Modellvertrags-ID der aktiven Kohorte (`+decision_probability=…`).
 * Alt-Kohorten ohne Suffix sind `raw`. Bewusst getrennt von
 * `gateStageLabel`: Der Modus sagt, *was* das Modell vorhersagt (Ereignis-
 * Wahrscheinlichkeit), die Stufe sagt, *wie weit* die Kalibrierung ist.
 */
export function decisionProbabilityModeOf(
  modelContract: string | null | undefined,
): string {
  const marker = "+decision_probability=";
  if (!modelContract || !modelContract.includes(marker)) return "raw";
  return modelContract.split(marker)[1]?.split("+")[0] || "raw";
}

/**
 * Klartext-Label zum Entscheidungs-Modus — ohne Code-Suffix im Klartext.
 *
 * Das Präfix „Ereignis-P“ ist Absicht: Der Modus beantwortet die Frage „woher
 * kommt die Zahl, die als Ereignis-Wahrscheinlichkeit gemeldet wird?“, und
 * nicht „wie weit ist die Kalibrierung?“ — das ist die Freigabe-Stufe
 * (`gateStageShortLabel`). Zwei verschiedene `raw` (Pfad-Modus `raw` vs.
 * Gate-Stufe `raw`) standen vorher unbeschriftet nebeneinander.
 */
export function decisionModeLabel(mode: string | null | undefined): string {
  if (!mode || mode === "raw") return "Ereignis-P: roh (Altbestand)";
  if (mode === "platt_logistic") return "Ereignis-P: kalibriert (Platt)";
  return "Ereignis-P: entkoppelt";
}

/**
 * Kurzlabel der Freigabe-Stufe (`gate_stage`) für den Banner.
 *
 * Bewusst ein **eigenes** Vokabular neben dem Ereignis-Modus: „Sammeln“,
 * „Vorläufig“ und „Aktiv“ beschreiben den Reifegrad der Kalibrierung, nicht
 * die Herkunft der Wahrscheinlichkeit. Die Zahl der Stichprobe steht daneben
 * in der Kachel — hier kein zweiter Zähler.
 */
export function gateStageShortLabel(stage: string | null | undefined): string {
  if (stage === "calibrated") return "Aktiv";
  if (stage === "calibrated_early") return "Vorläufig";
  return "Sammeln";
}

/**
 * Startpunkt des Labor-Knopfs: die aktive Regime-Kante. Frühere Zeiträume
 * (z. B. 01.04.2026) bleiben der API vorbehalten — `validate_from_date` in
 * `app/replay_job.py` prüft weiterhin jeden Zeitraum bis gestern —, aber kein
 * zweiter gleichwertiger Knopf mehr (weniger Rauschen in der Karte
 * „Freigabe-Stufe, Stichprobe & Aktionen“, früher „Gate-Status & Pipeline“).
 */
export const REPLAY_OPTIONS = [
  { fromDate: "2026-07-01", label: "Historie nachrechnen (seit 01.07.2026)" },
] as const;
