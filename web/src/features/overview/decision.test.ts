import { describe, expect, it } from "vitest";
import type { OverviewResponse, Station } from "../../api/types";
import {
  biasLine,
  blockedAnswers,
  blockingReasonItems,
  formatBlockingReason,
  getDecisionView,
  isDecisionReleased,
  priceAgeLabel,
  recommendationWindowMode,
  validityLabel,
} from "./decision";

const stations: Station[] = [
  { station_id: "a", city: "Frankfurt", name: "A", price: 1.70, fresh: true, observed_at: null },
  { station_id: "b", city: "Frankfurt", name: "B", price: 1.75, fresh: true, observed_at: null },
];
function response(action: "refuel_now" | "wait" | "refuel_elsewhere" | "no_advice", overrides: Record<string, unknown> = {}): OverviewResponse {
  return {
    generated_at: "2026-11-28T10:00:00Z",
    decide: {
      primary: { action, station: { id: "a", name: "A", price_now: 1.70, maps_url: "https://maps.example/a" }, recommended_window: null, expected_saving_eur: 2.5, p_correct: null, confidence_badge: "medium", reason_short: "Serverbegründung" },
      alternatives_nearby: [], valid_until: "2026-11-28T10:30:00Z", ...overrides,
    },
    stats_summary: {}, episodes: { count: 0, episodes: [] }, day: null,
  } as OverviewResponse;
}

describe("Übersicht: Entscheidungszustände", () => {
  it("priorisiert Offline vor vorhandenen Daten", () => {
    expect(getDecisionView(response("refuel_now"), true, stations).state).toBe("offline");
  });
  it("bildet Jetzt tanken, Warten und Woanders tanken direkt aus der API ab", () => {
    expect(getDecisionView(response("refuel_now"), false).state).toBe("refuel");
    expect(getDecisionView(response("wait"), false).state).toBe("wait");
    expect(getDecisionView(response("refuel_elsewhere"), false)).toMatchObject({
      state: "elsewhere",
      title: "Woanders tanken",
      saving: 2.5,
    });
  });
  it("übersetzt technische Sperrcodes in verständliche Hinweise", () => {
    expect(formatBlockingReason("quality_missing")).toContain("Prognosegüte");
    // Früher teilten sich diese Codes einen Text und erschienen doppelt.
    const texts = ["price_missing", "station_unusable", "data_stale", "forecast_expired", "neuer_code"]
      .map((code) => formatBlockingReason(code));
    expect(new Set(texts).size).toBe(texts.length);
    expect(formatBlockingReason("m7_pending")).toBe("Statistische Freigabe fehlt.");
    expect(formatBlockingReason("Kalibrierungsfreigabe steht aus.")).toBe("Kalibrierungsfreigabe steht aus.");
  });
  it("zeigt kompakte Gründe, erklärt die Regimeprüfung ohne Betreiber-Hinweis und begrenzt sie auf zwei", () => {
    expect(blockingReasonItems(["m7_pending", "regime_check_pending"])).toEqual([
      {
        code: "m7_pending",
        text: "Statistik",
        detail: "Brier-Skill noch nicht sicher besser als Vergleich.",
      },
      {
        code: "regime_check_pending",
        text: "Marktregel",
        detail: "Prüfung offen.",
      },
    ]);
    expect(blockingReasonItems(["m7_pending", "regime_check_pending", "quality_missing"])).toHaveLength(2);
    expect(blockingReasonItems(["", "   "])).toEqual([]);
    expect(blockingReasonItems(["price_stale"])).toEqual([
      {
        code: "price_stale",
        text: "Aktueller Preis ist veraltet",
        detail: null,
      },
    ]);
  });
  it("erkennt eine aktive Freigabe nur mit gültigem Fenster und nicht abgelaufener Frist", () => {
    const now = Date.parse("2026-11-28T10:00:00Z");
    const released = response("wait", {
      decision_ready: true,
      primary: {
        action: "wait",
        station: { id: "a", name: "A", price_now: 1.70 },
        recommended_window: {
          start: "2026-11-28T11:00:00Z",
          end: "2026-11-28T12:00:00Z",
          expected_price: 1.65,
        },
        expected_saving_eur: 2,
        p_correct: 0.7,
        confidence_badge: "medium",
        reason_short: "OK",
      },
      valid_until: "2026-11-28T10:30:00Z",
    }).decide;
    expect(isDecisionReleased(released, now)).toBe(true);
    expect(isDecisionReleased(released, Date.parse("2026-11-28T10:30:00Z"))).toBe(false);
    expect(isDecisionReleased({ ...released, decision_ready: false }, now)).toBe(false);
    expect(isDecisionReleased({ ...released, valid_until: null }, now)).toBe(false);
    expect(isDecisionReleased(undefined, now)).toBe(false);
  });
  it("unterscheidet engen Preisbereich von Preisvergleich", () => {
    expect(getDecisionView(response("no_advice"), false, stations).state).toBe("compare");
    const close = stations.map((station) => ({ ...station, price: 1.70 }));
    expect(getDecisionView(response("no_advice"), false, close).state).toBe("close");
  });
  it("veröffentlicht bei gesperrter Entscheidung weder Handlung noch erwartete Ersparnis", () => {
    const blocked = getDecisionView(response("wait", {
      decision_ready: false,
      blocking_reasons: ["Zu wenig belastbare Daten"],
    }), false, stations);
    expect(blocked).toMatchObject({
      state: "compare",
      title: "Preisvergleich",
      price: 1.70,
      stationName: "A",
      validUntil: null,
      saving: null,
    });
    expect(blocked.title).not.toBe("Warten");
    // Keine doppelten Sperrtexte: Die Begründung steht im Statusbanner, die
    // Karte benennt die Tatsache und behauptet keinen Vorteil.
    expect(blocked.detail).toBe("Günstigster frischer Preis im Vergleich.");
    expect(blocked.biasLine).toBeNull();
  });
  it("erfindet aus einem gesperrten oder fehlenden Datensatz keinen Preis", () => {
    expect(getDecisionView(null, false).state).toBe("forecast");
    const blocked = getDecisionView(response("no_advice"), false, []);
    expect(blocked).toMatchObject({ state: "forecast", price: null, stationName: null, saving: null });
  });
  it("formuliert aktive und widerspruchsfreie AP5-Hinweise für Jetzt tanken und Warten", () => {
    const refuelView = getDecisionView(
      response("refuel_now", {
        calibrated: false,
        gate_n: 7,
        primary: {
          action: "refuel_now",
          station: { id: "a", name: "A", price_now: 1.70 },
          recommended_window: {
            start: "2026-11-28T16:00:00Z",
            end: "2026-11-28T18:00:00Z",
            expected_price: 1.759,
          },
          expected_saving_eur: 0,
          p_correct: null,
          confidence_badge: "low",
          reason_short: "Jetzt tanken.",
        },
      }),
      false,
      stations,
    );
    expect(refuelView.confidenceLabel).toBe("Basis-Prognose (Lernphase)");
    expect(refuelView.learningLine).toBe(
      "Vorhersage wird noch anhand echter Tankdaten verfeinert (7 von 100 Tagen gesammelt).",
    );
    expect(refuelView.biasLine).toBe(
      "Jetzt tanken lohnt sich: Im Fenster 17:00–19:00 Uhr wird es voraussichtlich ~5,9 ct/L teurer.",
    );

    const waitLine = biasLine({
      primary: {
        action: "wait",
        station: { id: "a", name: "A", price_now: 1.76 },
        recommended_window: {
          start: "2026-11-28T16:00:00Z",
          end: "2026-11-28T18:00:00Z",
          expected_price: 1.71,
        },
        expected_saving_eur: 2,
        p_correct: 0.7,
        confidence_badge: "low",
        reason_short: "",
      },
      alternatives_nearby: [],
      valid_until: null,
    });
    expect(waitLine).toBe(
      "Warten lohnt sich: Im Fenster 17:00–19:00 Uhr wird es voraussichtlich ~5 ct/L günstiger.",
    );
  });
});

describe("Gesperrte Freigabe: drei getrennte Antworten", () => {
  const fresh = (stationId: string, name: string, price: number, isFresh = true): Station => ({
    station_id: stationId,
    city: "Frankfurt",
    name,
    price,
    fresh: isFresh,
    observed_at: "2026-11-28T09:50:00Z",
  });

  /** Gesperrte Entscheidung; `subject` ist der Preis, den die Seite zeigt. */
  const blocked = (
    priceNow: number,
    options: { fresh?: boolean; reasons?: string[] } = {},
  ) => {
    const decide = response("no_advice", {
      decision_ready: false,
      blocking_reasons: options.reasons ?? ["quality_missing"],
    }).decide as unknown as {
      primary: { station: Record<string, unknown> };
      blocking_reasons?: string[];
    };
    decide.primary = {
      ...decide.primary,
      station: { ...decide.primary.station, price_now: priceNow, fresh: options.fresh ?? true },
    };
    return decide;
  };

  it("gibt ohne Entscheidung nichts aus — kein erfundener Zustand", () => {
    expect(blockedAnswers(undefined, stations)).toBeNull();
    expect(blockedAnswers(null, [])).toBeNull();
  });

  it("bleibt bei aktiver Freigabe still", () => {
    const released = response("wait", { decision_ready: true }).decide;
    expect(blockedAnswers(released, stations)).toBeNull();
  });

  it("nimmt den Preis, den die Seite zeigt — nicht den der Primärstation", () => {
    // Die Waage zeigt in der gesperrten Ansicht den günstigsten frischen Preis.
    const view = blockedAnswers(blocked(1.70), [fresh("b", "B", 1.65)], {
      stationId: "b",
      name: "B",
      price: 1.65,
      fresh: true,
    });
    expect(view?.price.value).toBe("1,650 €/L");
    expect(view?.price.detail).toContain("B ·");
    expect(view?.price.paused).toBe(false);
  });

  it("trennt Marktvergleich von Prognose und nennt den Rang im Feld", () => {
    const view = blockedAnswers(blocked(1.70), [fresh("a", "A", 1.70), fresh("b", "B", 1.75)], {
      stationId: "a",
      name: "A",
      price: 1.70,
      fresh: true,
    });
    expect(view?.price.kicker).toBe("Marktvergleich · keine Prognose");
    expect(view?.price.title).toBe("Preis-Einordnung jetzt");
    expect(view?.price.value).toBe("1,700 €/L");
    expect(view?.price.detail).toBe("A · Günstigster der 2 frischen Preise im Vergleich.");
  });

  it("nennt günstigere Stationen, ohne einen Vorteil zu behaupten", () => {
    const view = blockedAnswers(blocked(1.70), [fresh("a", "A", 1.79), fresh("b", "B", 1.75)], {
      stationId: "a",
      name: "A",
      price: 1.79,
      fresh: true,
    });
    expect(view?.price.detail).toBe("A · 1 von 2 frischen Preisen sind günstiger.");
  });

  it("vergleicht den Umweg nur mit zwei frischen Preisen", () => {
    const view = blockedAnswers(blocked(1.70), [fresh("a", "A", 1.70), fresh("b", "B", 1.65)], {
      stationId: "a",
      name: "A",
      price: 1.70,
      fresh: true,
    });
    expect(view?.detour.paused).toBe(false);
    expect(view?.detour.value).toBe("1,650 €/L");
    expect(view?.detour.detail).toContain("ohne Fahrtkosten");
    expect(view?.detour.detail).not.toContain("günstiger als");
    expect(view?.detour.detail).not.toContain("€/L günstiger");
  });

  it("pausiert den Umweg-Vergleich, wenn der gezeigte Preis nicht frisch ist", () => {
    const view = blockedAnswers(blocked(1.70, { fresh: false }), [fresh("a", "A", 1.70), fresh("b", "B", 1.65)], {
      stationId: "a",
      name: "A",
      price: 1.70,
      fresh: false,
    });
    expect(view?.price.paused).toBe(true);
    expect(view?.price.detail).toBe("A · Preis nicht frisch — kein Rang im Feld.");
    expect(view?.detour.paused).toBe(true);
    expect(view?.detour.value).toBe("—");
    expect(view?.detour.detail).toBe("Eigener Preis nicht frisch — Vergleich pausiert.");
  });

  it("pausiert den Umweg-Vergleich ohne zweite frische Station", () => {
    const view = blockedAnswers(blocked(1.70), [fresh("a", "A", 1.70)], {
      stationId: "a",
      name: "A",
      price: 1.70,
      fresh: true,
    });
    expect(view?.detour.paused).toBe(true);
    expect(view?.detour.detail).toBe("Keine zweite frische Station — Vergleich pausiert.");
    expect(view?.price.detail).toBe("A · Günstigster der 1 frischen Preise im Vergleich.");
  });

  it("hält die Warte-Empfehlung an und nennt genau einen Grund", () => {
    const view = blockedAnswers(blocked(1.70, {
      reasons: ["quality_missing", "regime_check_pending"],
    }), [fresh("a", "A", 1.70)], { stationId: "a", name: "A", price: 1.70, fresh: true });
    expect(view?.wait.title).toBe("Heute oder später?");
    expect(view?.wait.kicker).toBe("Warte-Empfehlung · pausiert");
    expect(view?.wait.value).toBe("Pausiert");
    expect(view?.wait.detail).toBe(formatBlockingReason("quality_missing"));
    expect(view?.wait.detail).not.toContain("Regime");
  });

  it("gibt ohne gemeldeten Sperrgrund nicht vor, einen zu kennen", () => {
    const view = blockedAnswers(blocked(1.70, { reasons: [] }), [], {
      stationId: "a",
      name: "A",
      price: 1.70,
      fresh: true,
    });
    expect(view?.wait.detail).toBe("Freigabe steht aus — Grund nicht gemeldet.");
    expect(view?.price.value).toBe("1,700 €/L");
    expect(view?.price.detail).toBe("A · Kein frischer Vergleichspreis im Feld.");
  });

  it("erfindet ohne Preis keine Zahl", () => {
    const decide = blocked(Number.NaN);
    (decide as unknown as { primary: { station: Record<string, unknown> } }).primary.station = {
      id: "a",
      name: "A",
    };
    const view = blockedAnswers(decide, [], { stationId: "a", name: "A", price: null, fresh: false });
    expect(view?.price.value).toBe("—");
    expect(view?.price.detail).toBe(
      "A · Kein Preis verfügbar — Einordnung folgt mit der ersten Meldung.",
    );
    expect(view?.price.paused).toBe(true);
  });
});

describe("Entscheidungsgültigkeit", () => {
  it("zeigt Ablaufzeit, Countdown im letzten 30-Minuten-Fenster und Ablauf", () => {
    const until = "2026-11-28T10:30:00Z";
    expect(validityLabel(until, Date.parse("2026-11-28T09:00:00Z"))).toBe("bis 11:30");
    expect(validityLabel(until, Date.parse("2026-11-28T10:20:00Z"))).toBe("10 Min. verbleibend");
    expect(validityLabel(until, Date.parse("2026-11-28T10:30:01Z"))).toBe("abgelaufen");
  });
  it("gibt bei null oder ungültiger Frist einen Gedankenstrich aus", () => {
    expect(validityLabel(null)).toBe("—");
    expect(validityLabel("keine Zeit")).toBe("—");
  });
});

describe("Chart-Gate des Empfehlungsfensters", () => {
  const window = {
    start: "2026-11-28T16:00:00Z",
    end: "2026-11-28T18:00:00Z",
    expected_price: 1.71,
  };
  const withWindow = (
    action: string,
    overrides: Record<string, unknown> = {},
  ) =>
    recommendationWindowMode(
      response("wait", {
        decision_ready: true,
        primary: {
          action,
          station: { id: "a", name: "A", price_now: 1.7 },
          recommended_window: window,
          expected_saving_eur: null,
          p_correct: null,
          confidence_badge: "low",
          reason_short: "",
        },
        ...overrides,
      }).decide,
    );

  it("erlaubt grün nur mit Freigabe und aktiver Handlung mit gültigem Zielfenster", () => {
    expect(withWindow("wait")).toBe("advice");
    expect(withWindow("refuel_now")).toBe("advice");
  });

  it("zeigt bei gesperrter Freigabe oder no_advice nur das neutrale Modellfenster", () => {
    expect(withWindow("wait", { decision_ready: false })).toBe("modeled");
    expect(withWindow("no_advice")).toBe("modeled");
    expect(withWindow("refuel_elsewhere")).toBe("modeled");
  });

  it("lässt ein fehlendes oder ungültiges Fenster ganz weg", () => {
    expect(
      recommendationWindowMode(
        response("wait", { decision_ready: true }).decide,
      ),
    ).toBe("hidden");
    expect(
      recommendationWindowMode(undefined),
    ).toBe("hidden");
    const invalid = withWindow("wait");
    expect(invalid).toBe("advice");
    expect(
      recommendationWindowMode(
        response("wait", {
          decision_ready: true,
          primary: {
            action: "wait",
            station: { id: "a", name: "A", price_now: 1.7 },
            recommended_window: { start: "2026-11-28T18:00:00Z", end: "2026-11-28T16:00:00Z", expected_price: 1.71 },
            expected_saving_eur: null,
            p_correct: null,
            confidence_badge: "low",
            reason_short: "",
          },
        }).decide,
      ),
    ).toBe("hidden");
  });
});

describe("priceAgeLabel", () => {
  it("nennt das Alter der Messung, auf der der Preis beruht", () => {
    const now = Date.parse("2026-12-06T10:00:00Z");
    expect(priceAgeLabel({ observed_at: "2026-12-06T09:48:00Z" }, now)).toBe("vor 12 Minuten");
  });
  it("nennt auch ein älteres Messalter, statt es zu beschönigen", () => {
    const now = Date.parse("2026-12-06T10:00:00Z");
    expect(priceAgeLabel({ observed_at: "2026-12-06T08:00:00Z" }, now)).toBe("vor 2 Stunden");
  });
  it("erfindet ohne Messzeitpunkt kein Alter", () => {
    expect(priceAgeLabel(null)).toBe("—");
    expect(priceAgeLabel({ observed_at: "kein-datum" })).toBe("—");
  });
});
