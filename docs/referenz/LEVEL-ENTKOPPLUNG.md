# Tagesform und Niveau — Phase 2: Entkopplung

> Stand: 04.12.2026 · Phase 2 der Niveau-Korrektur · App-Version **0.89.0** ·
> Beleg für die beabsichtigte Prognoseänderung (R5-Nachweis)

## Inhaltsverzeichnis

- [Defekt](#defekt)
- [Zerlegung](#zerlegung)
- [Adaptives Niveau](#adaptives-niveau)
- [Mittagssprung-Schutz](#mittagssprung-schutz)
- [AR(2) und Block-Bootstrap auf den Restresiduen](#ar2-und-block-bootstrap-auf-den-restresiduen)
- [Niveau-Drift-Unsicherheit über den Horizont](#niveau-drift-unsicherheit-über-den-horizont)
- [Startanker der 12-Uhr-Projektion](#startanker-der-12-uhr-projektion)
- [PIT-sauberer Conformal-Split](#pit-sauberer-conformal-split)
- [A/B-Backtest](#ab-backtest)
- [Wann läuft der A/B?](#wann-läuft-der-ab)
  - [Was automatisiert ist — und was nicht](#was-automatisiert-ist--und-was-nicht)
  - [Woher weiß ich, was produktiv läuft?](#woher-weiß-ich-was-produktiv-läuft)
- [Ergebnis](#ergebnis)
- [Grenzen](#grenzen)
- [Legacy-Modus und Rückwärtsvertrag](#legacy-modus-und-rückwärtsvertrag)
- [Verifikation](#verifikation)

## Defekt

Die frühere `level_gap()` behandelte das Preisniveau als **Tagesgröße**: Median
der In-Sample-Residuen des letzten *abgeschlossenen* Tages, wirksam erst ab
`steps > 0` (also nie im laufenden Mittagssegment) und mit voller Rückkehr am
nächsten Morgen. Ein Marktsprung braucht damit einen vollen Tag Verzug; im
Segment `[12:00, 12:00)` veröffentlichte das Modell nach einem Mittagssprung
bis zu 4–6 ct/L am Markt vorbei. Ein Teil davon kam über den AR(2)-Zustand
zurück — der Zustand trug den Sprung als Residuum und wurde dann noch einmal
auf den bereits niveau-korrigierten Pfad addiert (doppelte Zählung).

## Zerlegung

| Größe | Bedeutung | Quelle |
|---|---|---|
| `g(s)` | Tagesform je Slot (Wochentag/Stunde/Feiertag), 42-Tage-Profil | `features`, `_profile_level` (unverändert) |
| `ΔL_t` | kausaler, robuster Niveau-Zustand aus `r_τ = y_τ − g(s_τ)` | `adaptive_level_detail` |
| `e_τ = r_τ − ΔL_τ` | Restresiduum für AR(2) und Tagesblöcke | `fit` |

Der Punktpfad ist `g(s) + ΔL_t + AR(2)(e) + Drift·steps`. Der Drift bleibt ein
**Trend** (wirkt ab `steps > 0`), das Niveau ist eine **Messung** und wirkt
sofort ab `steps >= 0` — auch im laufenden Segment, in dem ein Sprung sichtbar
ist, der nächste erlaubte Erhöhungspunkt aber noch aussteht.

## Adaptives Niveau

Alles kausal, nur Vergangenheit (`engine/models.py`, Konstanten mit `ADAPTIVE_LEVEL_`):

| Schritt | Regel | Konstante |
|---|---|---|
| Fenster | letzte 72 h, sonst alle Punkte | `ADAPTIVE_LEVEL_WINDOW_HOURS = 72` |
| Seed | gewichteter Median der ersten 3 h | `ADAPTIVE_LEVEL_SEED_HOURS = 3` |
| Update | EWMA mit Zeitlücken-Gewicht `α = 1 − exp(−Δt/τ)`, τ aus 45 min Halbwertszeit | `ADAPTIVE_LEVEL_HALF_LIFE_MINUTES = 45` |
| Dämpfung | Innovation auf ±3σ getrimmt, dann Huber `min(1, 1,345·σ/\|d\|)` mit σ = 3 ct/L | `ADAPTIVE_LEVEL_TRIM_SIGMA`, `ADAPTIVE_LEVEL_HUBER_SCALE_EUR` |
| Alter | Zustand am Cutoff × `0,5^(Alter / 180 min)` | `ADAPTIVE_LEVEL_AGE_HALF_LIFE_MINUTES = 180` |
| Rauschen | unter 1 ct/L gilt das Niveau als Rauschen (0) | `MARKET_DRIFT_NOISE_FLOOR_EUR` |
| Deckel | ±30 ct/L als Artefakt-Schutz | `ADAPTIVE_LEVEL_CAP_EUR = 0.30` |

Der Deckel ist bewusst **nicht** die 10-ct-Grenze der früheren Tages-Lücke:
Die Lücke maß den Abstand zum gestrigen Tagesmedian (ein Tag — 10 ct sind dort
schon Extrem), der Zustand misst den Abstand zum **42-Tage-Mittelprofil**. Ein
Markt kann sich über sechs Wochen um 20–30 ct bewegen; ein 10-ct-Deckel würde
die Korrektur genau dann abschneiden, wenn sie am meisten leistet (im
A/B-Backtest war das der einzige Grund für eine +12-h-Verschlechterung, siehe
[Grenzen](#grenzen)). Die Skala der Dämpfung ist bewusst fest (3 ct/L) und
nicht datengetrieben: Ein MAD der Residuen kollabiert genau dann, wenn das
Niveau die Störung *ist* — die Dämpfung würde das Signal wegdefinieren.

## Mittagssprung-Schutz

`12:00–13:30` Uhr Ortszeit ist der volatile Peak. Beobachtungen aus diesem
Fenster wiegen bei der Zustandsbildung nur `ADAPTIVE_LEVEL_NOON_WEIGHT = 0,35`.
Eine einzelne 12-Uhr-Spitze wird damit nicht als dauerhafter Niveauwechsel in
den Abend fortgeschrieben; eine anhaltende Anhebung lernt der Zustand in den
Stunden danach trotzdem (Halbwertszeit 45 min). Der Test
`test_noon_spike_is_damped_against_a_sustained_step` hält das fest: Ein
einzelner +6-ct-Tick erzeugt höchstens 35 % des Niveaus, das derselbe Schritt
dauerhaft erzeugt.

## AR(2) und Block-Bootstrap auf den Restresiduen

- **AR(2)** lernt auf dem kontinuierlichen Rest `e_τ = r_τ − ΔL_τ`; der
  Zustand am Cutoff ist `e` der letzten beiden Punkte. Ein historischer
  Niveau-Drift kommt damit nicht ein zweites Mal auf den korrigierten Pfad.
- **Tagesblöcke** ziehen die tagesweise bereinigte Profilabweichung
  `r − Median(ΔL_τ am selben Tag)`. Die *Unsicherheit über das künftige
  Tagesniveau* bleibt real und wird als eigener Baustein `level_offsets_eur`
  je gezogenem Tag mitgeführt (`method =
  daily_level_offsets_centered_median_zero`).
- **Niveaubrüche werden vorher herausgerechnet** (seit 0.92.0,
  `_remove_level_steps`): Nach einem Preisrutsch lagen die alten Tage um den
  vollen Sprung über dem heutigen Niveau. Ihre bei +9 ct gekappten Offsets
  hoben den veröffentlichten Median tagelang über den Punktpfad. Im
  synthetischen Fall (−10 ct) sinkt der Versatz von 7,3–9,8 ct auf 0,2–1,2 ct.
  Ein nur wanderndes Niveau zählt nicht als Bruch und bleibt im Band. Das
  Artefakt trägt `level_offsets = step_adjusted`.
- **Zentrierung dieses Bausteins ist ziehungsgewichtet**, nicht ungewichtet:
  Der Median der Tagesniveaus über alle Trainingstage ist bei einem
  Regimewechsel *nicht* der Median der gezogenen Tage, weil die Ziehung die
  jüngeren Tage exponentiell bevorzugt. Genau daran verschob sich der
  Pfad-Median um den vollen Niveauunterschied, während der Punkt richtig
  war (der Regressionsfall `test_probabilities.py::
  test_upper_quantiles_after_noon_…` zeigte 30 ct). Es gilt deshalb dieselbe
  Regel wie in `_sanitize_residual_blocks`: gewichtetes Zentrum, und wenn die
  drei jüngsten Tage geschlossen um mehr als 5 ct abweichen, folgt das Zentrum
  der Gegenwart. Der Baustein ist zusätzlich auf
  `ADAPTIVE_LEVEL_OFFSET_FENCE_EUR = 0,09` begrenzt — derselbe untere Zaun
  wie für die Tagesblöcke: Ein Sechs-Wochen-Regimeunterschied gehört in das
  Niveau, nicht in die Tagesstreuung.

## Niveau-Drift-Unsicherheit über den Horizont

Der adaptive Anker misst das Niveau **am Cutoff**. Wie weit es in den nächsten
Stunden weiterwandert, ist eine Verteilung — und genau die fehlte den
niveau-bereinigten Residuen: Der Block-Bootstrap zieht `r − Median(ΔL_τ am
Tag)`, die Anker-Drift selbst ist dort herausgerechnet. Im 28-Tage-Holdout
(Frankfurt/E10, 02.–29.11.2026) zeigte sich das als **schmalere** 95-%-Hülle
bei +6 h: `sharpness95` 16,54 → 16,12 ct/L, PICP95 64,10 % → 61,54 %, obwohl
Signed Bias und MAE auf allen primären Horizonten massiv fielen.

Seit 0.87.0 trägt jeder Bootstrap-Pfad zusätzlich eine horizontabhängige
Niveau-Drift-Störung:

```
δ_b(h) = ε_b · σ̂_ΔL · min(1, sqrt(max(0, h − 1) / 5))      h in Stunden ab dem Cutoff
```

- **Schätzung `σ̂_ΔL`** (`level_drift_sigma`, Artefaktfeld
  `market_drift.level_drift_sigma_eur`, je Kern): Median und MAD der
  historischen Sechs-Stunden-Änderungen `ΔL_τ − ΔL_{τ−6 h}` auf dem
  Trainingsraster, nur für Paare **innerhalb** eines lokalen Kalendertags
  (über Mitternacht misst die Differenz den Tageswechsel, nicht die
  Intraday-Wanderung). `1,4826 · MAD` ist die normal-äquivalente Streuung —
  robust gegen die einzelnen Preissprünge, die den Mittelwert dominieren.
  Gekappt auf `[0,4; 2,5] ct/L`: ganz ohne Drift wäre die Hülle bei +6 h
  systematisch zu schmal (ein ruhiger Markt ist nicht driftfrei), ein
  Sechs-Stunden-Fenster mit Regimewechsel soll die 95-%-Hülle nicht
  aufblähen. Ohne belastbare Schätzung (zu kurze Reihe, keine
  Niveau-Beobachtung) wird **nichts** modelliert: `applied = false` samt
  `reason` (`too_few_pairs` / `no_level`), `raw_eur`, `n_pairs` und `clipped`
  stehen daneben, der Rückfallwert 1,0 ct/L dokumentiert nur, was gegolten
  hätte („nicht geraten“, wie beim Feiertags-Dummy).
- **Ziehung ε_b**: zentriert und antithetisch (`±z` als Paare), also Summe
  **und** Median der Störung über die Pfade exakt 0. Ableitbar über
  `SeedSequence([seed, hours, LEVEL_DRIFT_SALT])` wie die gemeinsamen
  Tagesblöcke — der Marktgleichlauf über Stationen (A11) bleibt erhalten,
  ohne Prozesszustand.
- **Wirkung erst nach einer Stunde, dann Sättigung.** Bei `h ≤ 1 h` ist
  `δ = 0`; die bei +1 h abgenommene Schärfe bleibt unverändert. Bei +3 h trägt
  die Störung die halbe Varianz, bei +6 h erreicht sie `σ̂_ΔL` und bleibt dort.
  Eine Random-Walk-Fortschreibung mit `sqrt(h)` über sechs Stunden hinaus war
  gebaut und ist **wieder verworfen**: Sie ist durch nichts gemessen und bläht
  die lange Hülle messbar auf (synthetischer 28-Tage-Holdout, 300 Ziehungen,
  je Horizont gegen die gesättigte Fassung: `sharpness95` bei +24 h 17,58 →
  14,25 ct/L, bei +72 h 23,01 → 15,04 ct/L; WIS 1,35 → 1,26 bzw. 1,59 → 1,42,
  PICP95 98,8 → 96,3 % bzw. 98,7 → 96,0 % — bei Ziel 95 %). Die
  Mehr-Tages-Unsicherheit des Niveaus trägt bereits der gezogene
  Tagesniveau-Offset (`market_drift.level_offsets_eur`); der Baustein schließt
  die **Intraday**-Lücke, die dort herausgerechnet ist.
- **Nur die Pfade, nie `q50`.** Der Baustein wirkt ausschließlich auf die
  Bootstrap-Pfade. Zusätzlich wird je Zeitpunkt der gemeinsame Lageanteil
  abgezogen (Median der Pfade vor/nach der Störung), weil der Median einer
  **Summe** bei endlicher, schiefer Residuenstichprobe nicht der Summe der
  Mediane entspricht. Ergebnis: `q50_raw` ist **bitgleich** zum Lauf ohne den
  Baustein (Test: < 0,05 ct/L, gemessen 0).
- **Reihenfolge.** Der Baustein wird **vor** der 12-Uhr-Projektion, der
  Quantil-Ordnung und der Conformal-Kalibrierung addiert — jede spätere Stufe
  sieht die vollständige Verteilung. Die Projektion macht jedes Szenario
  wieder rechtlich zulässig (keine Anhebung innerhalb eines Segments) und
  erhält den Startanker (`h = 0 ⇒ δ = 0`). Weil die Störung **je Pfad**
  verschieden ist, schaltet `predict` für diesen Lauf die
  Schlüssel-Deduplizierung der Projektion (B15) ab (`key_dedup=False`): Sie
  setzt voraus, dass Zeilen mit gleichem Tageszug-Schlüssel bitgleich sind —
  mit Drift würde die Projektion eines Pfads still auf seine Schlüsselgruppe
  geschrieben. Gemessen an 400 Ziehungen: ohne die Abschaltung 63
  überschriebene Pfade, bis zu 15 ct/L Abweichung. Ohne Drift bleibt die
  Deduplizierung aktiv (bitgleich, Test). Der Preis ist Laufzeit: Die
  Projektion rechnet dann jeden Pfad (2000 Pfade, 168 h: 0,71 s → 1,69 s je
  Prognose). Bewusster Tausch — eine vektorisierte PAVA über alle Zeilen wäre
  ein eigener Schritt mit eigenem Bitgleichheitsnachweis.
- **Gemessene Grenze.** Der *veröffentlichte* `q50` läuft durch diese
  Projektion, und eine breitere Verteilung wird dort häufiger gepoolt: der
  Punktpfad kann um bis zu ~0,6 ct/L wandern (Median der Abweichung ~0,1
  ct/L über 24 h, gemessen mit 42 Trainingstagen und 2000 Ziehungen). Das ist
  kein Lagefehler des Bausteins, sondern die 12-Uhr-Regel; im gepaarten A/B-
  Lauf bleiben Signed Bias und MAE davon praktisch unberührt (+6 h: Bias
  −2,09 → −0,99 ct/L, MAE 3,92 → 1,82 ct/L bei gleichzeitig PICP95 94,1 →
  100 % und `sharpness95` 14,26 → 14,99 ct/L).
- **Unverändert:** Quantil-Ordnung, Startanker, `shared_draws`-Kopplung,
  PIT-Kalibrierung und der Legacy-Modus. Ein Altartefakt ohne
  `level_drift_sigma_eur` prognostiziert bitgleich wie bisher — der Baustein
  ist additiv und optional.

Der Baustein ist ein **Breiten**-Baustein: Er behebt die zu schmale
95-%-Hülle bei +6 h, er verschiebt keine Lage. Der Nachweis auf echten NAS-
Daten (`data-tools/ab_backtest.py --holdout-days 28`, Kriterien Signed Bias &
MAE, PICP95 ±1,00 pp, Ereignis-Brier) steht aus und ist als ausstehender
Betriebsnachweis geführt.

## Startanker der 12-Uhr-Projektion

`Config.anchor_projection = True` (Standard seit 0.86.0) hält den Startanker —
den ersten veröffentlichten Punkt am Cutoff — fest, statt ihn beim Poolen
einer späteren Anhebung mit anzuheben (`_start_anchor`, wirksam nur wenn
`index[0] == origin`, also im produktiven Aufruf). Teilraster im Backtest
bleiben bitgleich zum Ausschnitt des Vollrasters; dort gilt weiter die reine
12-Uhr-Projektion.

## PIT-sauberer Conformal-Split

`engine/conformal.py → assess_early` trennt jetzt **dreifach** zeitlich:

1. frühere zwei Drittel der Tage = Lernmenge, letztes Drittel = Prüfmenge;
2. innerhalb der Lernmenge: Isotonic-Kurve (PAVA) auf der **früheren** Hälfte,
   Conformal-Quantil auf der **späteren** Hälfte — dessen
   Nichtkonformitätswerte stammen aus der *out-of-sample* angewandten Kurve;
3. die Prüfmenge misst nur noch PICP gegen Zielabdeckung und Brier isotonisch
   gegen roh; seit 0.92.0 zusätzlich dieselbe Prüfung für die ausgespielte
   Wahrscheinlichkeit gegen die Trefferquote der Lernmenge.

Vorher saß das Quantil auf denselben Zeilen wie die Kurve (In-Sample) — die
Abdeckung der Prüfmenge war dadurch zu optimistisch. Reicht eine der drei
Mengen nicht, lautet der Status `insufficient_evidence`; es gibt keinen
Rückfall auf die In-Sample-Variante. Das Artefakt führt
`conformal_source = out_of_sample_temporal` und
`split = {method: nested_temporal_isotonic_then_conformal, outer, inner}`.

## A/B-Backtest

`data-tools/ab_backtest.py` vergleicht **gepaart** auf denselben Ursprüngen:

| Variante | Konfiguration |
|---|---|
| A (Referenz) | `level_anchor="legacy"`, `anchor_projection=False` |
| B (neu) | `level_anchor="adaptive"`, `anchor_projection=True` |

```bash
.venv/bin/python data-tools/ab_backtest.py \
  --history-csv <export.csv>            # oder --synthetic-days 70 ohne CSV
  --holdout-days 28 --bootstrap-samples 300 \
  --markdown docs/referenz/AB-NIVEAU.md --json /tmp/ab.json
```

Je Punkt (Ursprung × Horizont × Variante) werden gemessen: `bias_ct`,
`abs_bias_ct`, `mae_ct`, `delta_mae_ct` (Fehler der **Preisänderung** Δp̂ gegen
Δp), `pinball50/75`, `wis_ct` (80-%- und 95-%-Intervall), `picp95_pct`,
`sharpness95_ct`, `brier` („Warten lohnt sich“: Preis mindestens 1 ct/L unter
dem Anker), `saving_ct` (40-L-Kaufregel, θ = 1 ct/L) und `regret_ct`.
Paarweise Differenzen sind **B − A** je Ursprungstag, aggregiert über
Tagesblöcke und per Block-Bootstrap (Perzentil, 95 %) beurteilt.

**Niveauwechsel-Label ist point-in-time.** Nur Daten **vor** dem Ursprung
entscheiden, ob ein Wechsel sichtbar war: Median der letzten 2 h gegen den
Median des Fensters 8–10 h davor, Schwelle 3 ct/L (`pit_level_change`). Ein
Tages-Flag allein wäre zu grob: Bei einem 08:30-Ursprung liegt der
12-Uhr-Sprung *nach* dem Cutoff und ist für **beide** Modelle unvorhersehbar —
ihn mitzubewerten misst die Sprungvorhersage, nicht die Niveaukorrektur. Beide
Sichten stehen im Bericht (Kalendertag und point-in-time).

**Abnahmeregel** (`verdict`): B wird nur dann Standard, wenn an
Niveauwechsel-Ursprüngen MAE *und* |Bias| auf den **primären** Horizonten
(+1 h, +3 h, +6 h) signifikant besser sind (95-%-KI ohne 0 in Richtung B, ab 5
Tagesblöcken), auf dem **sekundären** Horizont (+12 h, das Fenster kreuzt die
nächste 12-Uhr-Grenze) nicht signifikant schlechter, und PICP95 (±1 pp) sowie
der Ereignis-Brier (+0,005) nicht schlechter werden. Ohne einen einzigen Block
ist ein Horizont **ohne Aussage** — er zählt weder als bestanden noch als
durchgefallen; ohne ausreichende Evidenz auf mindestens einem primären
Horizont lautet das Ergebnis „nein“.

## Wann läuft der A/B?

**Nicht bei jedem Refresh und nicht über `nas-up`.** Der Tagesbetrieb
(`python tankapp.py nas-up`, Modell-Refresh, Backtest, Kalibrierung) ändert
sich durch dieses Werkzeug nicht: Es ist ein **Messwerkzeug für eine
Modellentscheidung**, kein Laufzeitpfad. Es schreibt nur Berichte, nie ein
Artefakt, und das produktive Modell läuft davon unabhängig mit
`level_anchor="adaptive"`.

| Anlass | Aufruf |
|---|---|
| Nach einer Änderung an Niveau-, AR- oder Projektionslogik | einmal, mit der Standardzeile (synthetisch) + einmal gegen den echten Export |
| Einmalige Schließung der offenen Grenze (Echtmarkt) | einmal je Station/Sorte gegen ein **unangetastetes** Holdout |
| Wiederkehrend (Empfehlung: vierteljährlich, oder nach einem Regimewechsel) | Standardzeile plus echter Export, Berichte unter `results/` |

```bash
# 1) Synthetisch: prüft die Mechanik, ~1 Minute, keine Daten nötig
.venv/bin/python data-tools/ab_backtest.py \
    --markdown results/ab_synthetisch.md --json results/ab_synthetisch.json

# 2) Echtmarkt: braucht 42 Tage Training + Holdout in einem Export
.venv/bin/python data-tools/ab_backtest.py \
    --history-csv data/engine/influx_e10.csv.gz --fuel e10 --station <uuid> \
    --holdout-days 28 --bootstrap-samples 2000 \
    --markdown results/ab_e10.md --json results/ab_e10.json
```

Der Lauf ist bewusst **kein Cronjob**: Er braucht ein zeitlich unangetastetes
Holdout. Wer ihn täglich auf die jeweils frischesten Tage richtet, misst
dieselben Tage immer wieder und nennt das Evidenz.

### Was automatisiert ist — und was nicht

**Automatisiert (und sinnvoll):**

1. **Wächter in der CI** (`tests/test_ab_guard.py`): Der Lauf startet als
   echter Prozess auf dem reduzierten Fixture (zwei Ursprünge, 100 Ziehungen,
   ~12 s) und prüft den statistischen Kern — an sichtbaren Niveauwechsel-
   Ursprüngen muss B bei +1 h und +3 h signifikant besser sein. Eine
   Regression der Entkopplung fällt damit im Testlauf auf, ohne dass jemand
   an den Bericht denken muss. „Ohne Aussage“ gilt dort als ehrliches
   Ergebnis, nicht als Fehlschlag.
2. **Wiederkehrender Beleg per Timer** (Beobachtung, kein Abnahmeakt):

```bash
# /etc/systemd/system/tankapp-ab.service  (Type=oneshot, monatlich per .timer)
ExecStart=/bin/sh -c 'cd /mnt/user/appdata/TankApp \
  && .venv/bin/python data-tools/export_influx.py --fuel e10 --env-file data/influx.env \
       --since $(date -d "-60 days" +%%F) --out data/engine/influx_e10.csv.gz \
  && .venv/bin/python data-tools/ab_backtest.py --history-csv data/engine/influx_e10.csv.gz \
       --fuel e10 --holdout-days 28 --bootstrap-samples 1000 --role observation \
       --record-dir results/ab_e10'
```

   `--record-dir` schreibt `ab_<Stempel>.json`, `ab_<Stempel>.md` und
   `ab_latest.json` (kompakter Status für Monitoring und Nachschau);
   `--strict` macht aus jedem Urteil außer „adopted“ einen Exit-Code 1, damit
   `systemd`/Monitoring anschlagen kann.

**Bewusst nicht automatisiert:** Das **Umschalten des Produktionsmodells**.
Ein Lauf, der sich selbst zum Standard macht, würde eine statistische
Momentaufnahme in eine Dauerentscheidung verwandeln — genau das, was der
Abnahmeakt mit unangetastetem Fenster verhindert. Der Timer sammelt Belege und
meldet Widersprüche; die Entscheidung bleibt beim Commit (Config-Default plus
Documentation).

Ebenso bewusst kein Modell-Job im Worker (`archive`/`models`/`selection`/
`settlement`): Diese Jobs erzeugen die Publikation. Ein A/B-Lauf dort würde
minutenlang NAS-Zeit für eine Frage verbrauchen, die sich höchstens monatlich
ändert — und er braucht ein Fenster, das der Tagesbetrieb gerade *nicht*
anfasst.

### Drei Urteile, nicht zwei

`status` im JSON und die Kopfzeile im Bericht nennen drei Zustände:

| `status` | Bedeutung | Was zu tun ist |
|---|---|---|
| `adopted` | Kriterium erfüllt | nichts — B bleibt Standard |
| `rejected` | Kriterium verletzt | Befund prüfen; PICP95/Brier entscheiden auch ohne Niveauwechsel-Tage |
| `inconclusive` | Stichprobe kann die Frage nicht beantworten | Holdout verlängern (≥ 28 Tage), Ursprünge ergänzen (`--origin-times`) oder Schwelle senken (`--level-change-ct`) |

`inconclusive` ist der häufigste Fall, wenn man ein zu kurzes Holdout
wählt: In 14 Tagen kommen selten fünf Tage mit **sichtbarem** Niveauwechsel
zusammen. Deshalb ist der Default `--holdout-days 28`, und der Lauf gibt bei
Bedarf den konkreten Hinweis aus, statt still „nein“ zu melden.

### Woher weiß ich, was produktiv läuft?

Nicht über den A/B-Lauf, sondern aus der Veröffentlichung selbst:

- Das Modell-Artefakt trägt `market_drift.level_anchor` (`adaptive`/`legacy`)
  und `market_drift.adaptive_level_eur` (wirksames Niveau je Kern, mit
  `raw_eur`, `freshness`, `capped`, `reason`).
- Die Modell-Parameter der Veröffentlichung (`model_parameter_fields`,
  NAS-Lauf und Demo-Stack aus demselben Helfer) enthalten seit 0.86.0
  `level_anchor` und `level_anchor_eur`; die Labor-Karten „Modell &
  Parameter“ zeigen damit, welcher Modus gerechnet wurde. **Fehlt** das Feld,
  stammt die Prognose aus einem Alt-Artefakt — dann gilt der Rückfall auf die
  frühere Niveau-Lücke.

`--level-change-ct` wirkt auf **beide** Labels (Kalendertag und point-in-time);
`MIN_EVAL_POINTS = 50` verhindert, dass PICP95 und Brier auf einem Horizont mit
28 Punkten beurteilt werden, wo ein einzelner Treffer 3,6 pp Abdeckung
verschiebt.

## Ergebnis

Lauf vom 01.12.2026, synthetischer Testmarkt (`synthetic`, Seed 7), 70 Tage,
Holdout 28 Tage (2026-06-15 – 2026-07-12), Ursprünge 08:30/12:30/15:30
Ortszeit, 42-Tage-Trainingsfenster, 300 Bootstrap-Ziehungen → 280 Punkte je
Variante (43 davon an Niveauwechsel-Ursprüngen, 7 Tagesblöcke). Vollständiger
Bericht: [AB-NIVEAU.md](AB-NIVEAU.md).

| Horizont | MAE A (ct/L) | MAE B (ct/L) | Bias A | Bias B | WIS A | WIS B | PICP95 A/B (%) |
|---|---|---|---|---|---|---|---|
| +1 h | 2,46 | **1,06** | −2,03 | **−0,66** | 1,10 | **0,80** | 100,0 / 100,0 |
| +3 h | 3,85 | **1,32** | −3,52 | **−0,97** | 1,49 | **0,86** | 95,2 / 100,0 |
| +6 h | 3,92 | **1,82** | −2,09 | **−0,96** | 1,49 | **0,97** | 94,0 / 100,0 |
| +12 h | 3,12 | **1,94** | +1,51 | **+0,12** | 1,23 | **1,01** | 100,0 / 100,0 |

An Niveauwechsel-Ursprüngen (7 Tagesblöcke):

| Horizont | Rolle | MAE-Differenz B − A [95 %-KI] | WIS-Differenz B − A | Kriterium |
|---|---|---|---|---|
| +1 h | primär | −3,03 [−4,22; −1,71] | −0,63 [−0,90; −0,34] | signifikant besser |
| +3 h | primär | −4,43 [−6,14; −2,62] | −1,13 [−1,82; −0,59] | signifikant besser |
| +6 h | primär | −1,96 [−3,12; −0,81] | −0,51 [−0,88; −0,19] | signifikant besser |
| +12 h | sekundär | +0,17 [−0,05; +0,42] | +0,03 [−0,01; +0,08] | nicht schlechter |

**Urteil: Modell B ist Standard** (`level_anchor="adaptive"`,
`anchor_projection=True`, seit 0.86.0). Der abgenommene Brier („Warten lohnt
sich“) fällt ebenfalls durchgehend zugunsten von B: 0,245/0,213/0,227/0,118
gegen A 0,274/0,334/0,403/0,204. Das rein algebraische Ereignis „Preis über
dem Anker“ steht im JSON als `brier_above_anchor`; es ist am Anker als
lokalem Hoch systematisch schief (Basisrate 13–31 % statt 50 %) und deshalb
nicht abnahmegeeignet.

## Grenzen

- **Synthetischer Markt.** Der Lauf oben ist ein Nachweis der Mechanik, kein
  Echt-Daten-Nachweis: Der Testmarkt ist ein gedämpfter Niveau-Random-Walk
  (±8 ct) mit 12-Uhr-Anhebungen und Preissenkungen. Ein Lauf mit
  `--history-csv` auf einem zeitlich unangetasteten Export steht aus und wird
  im Bericht nachgetragen; bis dahin trägt die Entscheidung „B ist Standard“
  die Modelllogik und die Paarvergleiche, nicht die Marktrealität.
- **Entscheidungskennzahlen.** Netto-Ersparnis und Regret folgen der
  Punktprognose und verbessern sich mit B bei +1 h, +6 h und +12 h
  (Ersparnis 0,40/1,56/4,44 ct/L gegen 0,40/1,40/3,84 bei A) sowie beim
  Regret bei +1 h und +12 h; bei +3 h ist die Ersparnis minimal kleiner
  (1,23 gegen 1,26 ct/L) und der Regret minimal größer (0,34 gegen 0,30).
  Die Kaufregel ist kein Abnahmekriterium — die Abweichung steht im Bericht.
- **Startanker vs. Kalibrierung.** Der gehaltene Startanker verändert die
  Quantile am Cutoff (beabsichtigt). PICP95 und sharpness95 werden nach der
  finalen Projektion gemessen — die Werte oben beziehen sich also auf die
  veröffentlichte Verteilung, nicht auf die unprojizierte.
- **Evidenzmenge.** 7 Tagesblöcke tragen ein Perzentil-KI, aber keinen
  Nachweis über Marktphasen hinweg. Die Schwelle „5 Blöcke“ ist eine
  Vorab-Festlegung, keine statistische Garantie.

## Legacy-Modus und Rückwärtsvertrag

`Config.level_anchor` kennt `"adaptive"` (Standard) und `"legacy"`;
`Config.anchor_projection` schaltet den Startanker ab. `legacy` +
`anchor_projection=False` fährt die Kette von vor 0.86.0 **bitgleich** — das
ist der Regressionsanker in `tests/test_b0_invariance.py` (Goldwerte
unverändert) und die A-Seite des A/B-Backtests. Die frühere Niveau-Lücke bleibt
als Messgröße im Artefakt (`market_drift.level_gap_eur`), wirkt aber nur noch
im Legacy-Modus; `predict` erkennt ein Altartefakt ohne
`adaptive_level_eur` und fällt dann auf die Lücke zurück — nie auf ein stilles
Niveau 0.

## Verifikation

| Prüfung | Datei |
|---|---|
| Niveau liest den sichtbaren Schritt, wirkt im laufenden Segment | `tests/test_level_decoupling.py` |
| Mittagssprung wird gedämpft | `tests/test_level_decoupling.py` |
| AR-Zustand und Blöcke laufen auf niveau-bereinigten Residuen, Offsets zentriert | `tests/test_level_decoupling.py` |
| Startanker wird nie angehoben | `tests/test_level_decoupling.py` |
| Drift-Streuung wird robust geschätzt, gekappt und fällt ehrlich zurück | `tests/test_level_decoupling.py` |
| Drift wirkt erst nach 1 h, erreicht bei 6 h σ̂, ist mittelwert- und medianfrei | `tests/test_level_decoupling.py` |
| Drift lässt `q50_raw` und `q50` unverändert, verbreitert nur +6 h | `tests/test_level_decoupling.py` |
| Tagesniveau-Baustein verschiebt den Pfad-Median nicht (Regimewechsel) | `tests/test_probabilities.py` |
| PIT-Label ignoriert Sprünge nach dem Ursprung | `tests/test_level_decoupling.py` |
| Abnahmeregel (Signifikanz, sekundärer Horizont, „ohne Aussage“) | `tests/test_level_decoupling.py` |
| Bitgleichheit des Legacy-Modus (Goldwerte) | `tests/test_b0_invariance.py` |
| Conformal-Split dreifach getrennt | `tests/test_b2_calibration.py`, `engine/conformal.py` |

Reproduktion der Zahlen:

```bash
.venv/bin/python data-tools/ab_backtest.py --synthetic-days 70 --holdout-days 28 \
  --bootstrap-samples 300 --markdown /tmp/ab.md --json /tmp/ab.json
```
