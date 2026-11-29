import { useState } from "react";
import { M3Card, M3Chip } from "../../components/ui/index";
import { GLOSSARY } from "./terms";
import "../feature-pages.css";

export function GlossaryPage() {
  const [query, setQuery] = useState("");
  const terms = GLOSSARY.filter((t) =>
    `${t.term} ${t.de} ${t.short} ${t.long}`.toLowerCase().includes(query.toLowerCase()),
  );

  return (
    <M3Card
      eyebrow="Nachschlagewerk"
      title="Begriffe & Kennzahlen"
      actions={<M3Chip tone="neutral">{terms.length} Begriffe</M3Chip>}
    >
      <label className="glossary-search">
        Begriff suchen
        <input
          type="search"
          className="text-input"
          placeholder="z. B. Brier, MASE, Bodenkante …"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </label>

      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Begriff</th>
              <th>Definition &amp; Einordnung</th>
            </tr>
          </thead>
          <tbody>
            {terms.map((t) => (
              <tr key={t.id}>
                <th scope="row">
                  <div>{t.de}</div>
                  <small className="glossary-term-code">({t.term})</small>
                </th>
                <td>
                  <details className="glossary-details">
                    <summary>{t.short}</summary>
                    <p className="glossary-long">{t.long}</p>
                  </details>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!terms.length && <p className="muted-line">Keine Treffer.</p>}
    </M3Card>
  );
}
