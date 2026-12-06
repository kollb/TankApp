import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";

const REQUEST_TIMEOUT_MS = 20_000;

/** A timed request; timeout remains an error even if the transport ignores abort. */
export async function timedLabRequest<T>(request: () => Promise<T>, controller: AbortController): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let onAbort: (() => void) | undefined;
  const interrupted = new Promise<never>((_, reject) => {
    onAbort = () => reject(new Error("Aktualisierung abgebrochen"));
    controller.signal.addEventListener("abort", onAbort, { once: true });
    timer = setTimeout(() => {
      reject(new Error("Zeitüberschreitung bei der Aktualisierung"));
      controller.abort();
    }, REQUEST_TIMEOUT_MS);
  });
  try {
    return await Promise.race([request(), interrupted]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    if (onAbort) controller.signal.removeEventListener("abort", onAbort);
  }
}

export function requestLab<T>(path: string, controller: AbortController): Promise<T> {
  return timedLabRequest(() => api.get<T>(path, controller.signal), controller);
}

/**
 * Ist die Ansicht gerade wirklich sichtbar? (P2-1, seit 0.89.0)
 *
 * Ein Tab im Hintergrund — und ein Handy mit ausgeschaltetem Display — pollt
 * sonst weiter: Auf dem NAS sind das pro Poll-Takt fünf bis sieben
 * Influx-/Ledger-Pfade für Daten, die niemand ansieht. Kein Timer-Umbau: Der
 * nächste Ladevorgang wird einfach nicht geplant, solange `document.hidden`
 * gilt; beim Zurückkehren lädt `visibilitychange` sofort neu.
 */
function visibleNow(): boolean {
  return typeof document === "undefined" || document.visibilityState !== "hidden";
}

interface Resource<T> {
  path: string;
  data: T | null;
  error: unknown | null;
  stale: boolean;
}

/**
 * One last-successful response per resource, tagged with its exact scope. Scope changes never
 * expose the previous URL's data. Retries are scheduled after completion,
 * not at fixed intervals, so slow requests are not perpetually cancelled.
 */
export function useLabResource<T>(
  path: string | null,
  refreshKey: string,
  interval: number,
  validate?: (value: T) => boolean,
  scope: string = path ?? "",
): Resource<T> {
  const [stored, setStored] = useState<Resource<T> | null>(null);
  const latest = useRef<Resource<T> | null>(null);
  useEffect(() => {
    if (!path) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | null = null;
    const load = async () => {
      if (!visibleNow()) {
        // Nicht laden, sondern nur neu prüfen, bis der Tab wieder sichtbar ist.
        timer = setTimeout(load, 5_000);
        return;
      }
      controller = new AbortController();
      let retrySoon = false;
      try {
        const data = await requestLab<T>(path, controller);
        if (stopped) return;
        if (data == null || typeof data !== "object" || Array.isArray(data) || (validate && !validate(data))) {
          throw new Error("Ungültige Antwort bei der Aktualisierung");
        }
        retrySoon = (data as { refreshing?: boolean; stale?: boolean }).refreshing === true || (data as { stale?: boolean }).stale === true;
        const next: Resource<T> = { path: scope, data, error: null, stale: false };
        latest.current = next;
        setStored(next);
      } catch (error) {
        if (stopped) return;
        const previous = latest.current;
        const data = previous?.path === scope ? previous.data : null;
        const next: Resource<T> = { path: scope, data, error, stale: data !== null };
        latest.current = next;
        setStored(next);
      } finally {
        if (!stopped) timer = setTimeout(load, retrySoon ? 5_000 : Math.max(5_000, interval));
      }
    };
    // Zurück im Vordergrund: sofort einmal laden, statt auf den nächsten
    // Takt zu warten (die Daten könnten lange alt sein).
    const onVisible = () => {
      if (stopped || document.visibilityState === "hidden") return;
      if (timer !== undefined) clearTimeout(timer);
      void load();
    };
    document.addEventListener("visibilitychange", onVisible);
    void load();
    return () => {
      stopped = true;
      controller?.abort();
      if (timer !== undefined) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [path, refreshKey, interval, validate, scope]);

  return path && stored?.path === scope
    ? stored
    : { path: path ?? "", data: null, error: null, stale: false };
}
