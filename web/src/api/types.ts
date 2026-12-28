export type Fuel = "e10" | "e5" | "diesel";
export type DecisionAction = "refuel_now" | "wait" | "refuel_elsewhere" | "no_advice";

export interface ApiErrorPayload {
  error_code?: string;
  detail?: string;
  message?: string;
}

export interface BackupStatus {
  configured?: boolean;
  dir?: string | null;
  count?: number;
  monthly_count?: number;
  newest_at?: string | null;
  verified_newest_at?: string | null;
  age_hours?: number | null;
  stale_hours?: number;
  stale?: boolean;
  reason?: string | null;
  verified?: boolean;
  verified_count?: number;
  unverified_count?: number;
}

export interface HealthResponse {
  app?: string;
  version?: string | null;
  commit?: string | null;
  generated_at?: string | null;
  polling_error?: string | null;
  station_count?: number;
  influx_configured?: boolean;
  archive_configured?: boolean;
  jobs_enabled?: boolean;
  city_options?: Array<{ value: string; label: string }>;
  prices?: { fetched_at?: string | null; [key: string]: unknown };
  collector?: CollectorStatus;
  jobs?: Record<string, JobStatus | null>;
  alarms?: Array<{ code: string; severity: "error" | "warn"; message: string; job?: string }>;
  personal_data?: { read_protected?: boolean; [key: string]: unknown };
  performance?: Record<string, unknown>;
  backup?: BackupStatus;
  backup_status?: string | null;
  khpv?: KhpvStatus;
  models?: {
    published_at?: string | null;
    count?: number;
    calibrated?: boolean;
    decision_ready?: boolean;
    regime_monitor?: { status?: string; stations_affected?: number };
    [key: string]: unknown;
  };
  selection?: { published_at?: string | null; count?: number; error_code?: string | null };
  publication?: Record<string, unknown>;
  // A6 (0.90.0): Schreibzustand der Modell-Historie. `ok: null` = noch kein
  // Versuch; `history_write_failed` genau dann true, wenn `ok === false`.
  model_history?: {
    ok?: boolean | null;
    generation?: string | null;
    last_attempt_at?: string | null;
    last_ok_at?: string | null;
    error_code?: string | null;
    [key: string]: unknown;
  };
  history_write_failed?: boolean;
  [key: string]: unknown;
}

export interface DecisionStation {
  id: string;
  name: string;
  brand?: string;
  city?: string;
  price_now: number | null;
  last_price?: number | null;
  fresh?: boolean;
  dist_km?: number | null;
  maps_url?: string | null;
  [key: string]: unknown;
}

export interface DecisionWindow {
  start: string;
  end: string;
  expected_price: number | null;
  expected_min_price?: number | null;
  expected_saving_eur?: number | null;
  p?: number | null;
  p_raw?: number | null;
  p_normalized?: number | null;
  p_competitors?: number | null;
  score?: number | null;
  label?: string | null;
  [key: string]: unknown;
}

export interface DecisionAlternative {
  station_id: string;
  name: string;
  brand: string;
  city?: string;
  price: number | null;
  last_price?: number | null;
  delta_ct: number | null;
  detour_km: number | null;
  detour_km_source?: string | null;
  net_eur?: number | null;
  p_worth?: number | null;
  p_lohnt?: number | null;
  ref_price_fresh?: boolean;
  price_fresh?: boolean;
  maps_url?: string | null;
  [key: string]: unknown;
}

export interface DecisionTank {
  input?: string;
  range_km?: number | null;
  reserve_range_km?: number | null;
  state?: string | null;
  tank_percent?: number | null;
  tank_capacity_l?: number | null;
  free_capacity_l?: number | null;
  used_liters?: number | null;
  quantity_mode?: string | null;
  blocks_wait?: boolean;
  message?: string | null;
  [key: string]: unknown;
}

export interface DecisionQuantity {
  mode?: string;
  requested_liters?: number | null;
  used_liters?: number | null;
  available_liters?: number | null;
  adjusted?: boolean;
  source?: string;
  notice?: string | null;
}

export interface DecisionContext {
  liters?: number | null;
  liters_requested?: number | null;
  consumption_l_100km?: number | null;
  speed_kmh?: number | null;
  value_of_time_eur_h?: number | null;
  trip_mode?: string;
  [key: string]: unknown;
}

export interface KhpvStatus {
  mode: "off" | "observe" | "enforce" | string;
  active: boolean;
  legal_status?: string | null;
  valid_from?: string | null;
  valid_until?: string | null;
  effective_until?: string | null;
  cap_known?: boolean;
  cap_eur_l?: number | null;
  cap_valid_from?: string | null;
  cap_source?: string | null;
  cap_exceeded?: boolean;
  cap_stale?: boolean;
  notice?: string | null;
  last_cap_update?: string | null;
  fuels_with_cap?: string[];
  next_change_at?: string | null;
  caps?: Record<string, unknown>;
  status?: "ok" | "warn" | "blocked" | string;
  [key: string]: unknown;
}

export interface DecisionResponse {
  generated_at?: string;
  primary: {
    action: DecisionAction;
    station: DecisionStation;
    recommended_window: DecisionWindow | null;
    expected_saving_eur: number | null;
    expected_saving_median_eur?: number | null;
    p_correct: number | null;
    confidence_badge: "high" | "medium" | "low";
    reason_short: string;
  };
  alternatives_nearby: DecisionAlternative[];
  windows_today?: DecisionWindow[];
  windows_week?: DecisionWindow[];
  valid_until?: string | null;
  decision_ready?: boolean;
  calibrated?: boolean;
  tank?: DecisionTank | null;
  quantity?: DecisionQuantity | null;
  context?: DecisionContext | null;
  blocking_reasons?: string[];
  /** Hinweise ohne Sperrwirkung, z. B. `regime_scenario_pending`. */
  warnings?: string[];
  regime_notice?: { active?: boolean; message?: string; [key: string]: unknown } | null;
  khpv?: KhpvStatus | null;
  error_code?: string | null;
  [key: string]: unknown;
}

export interface DayPoint {
  timestamp: string;
  price: number | null;
  status: string;
  [key: string]: unknown;
}

export interface PriceBand {
  min?: number;
  max?: number;
  median?: number;
  lo?: number;
  hi?: number;
  q25?: number;
  q75?: number;
  days?: number | null;
  n_points?: number;
  [key: string]: unknown;
}

/** Zähler der Zeilen, die der Server beim Verlaufs-Read verworfen hat. */
export interface SkippedPoints {
  foreign_station?: number;
  out_of_window?: number;
  unreadable?: number;
}

export interface DaySeriesResponse {
  points: DayPoint[];
  n_points?: number;
  range_from?: string | null;
  range_to?: string | null;
  band?: PriceBand | null;
  error_code: string | null;
  [key: string]: unknown;
}

/**
 * Antwort von `/api/v1/series` (bzw. `overview.day`).
 *
 * P0: `station_id`/`city` nennen die Station, deren Preise diese Antwort
 * wirklich zeigt. Ohne Angabe löst der Server die Identität selbst auf
 * (erste Station des Polling-Sets) — das Chart darf die Kurve dann nicht
 * unter dem Namen einer anderen Station zeichnen. `skipped_points` zählt
 * verworfene Einzelzeilen (fremde Station, Zeitfenster, unlesbar): eine
 * solche Zeile kostet nicht mehr die ganze Ist-Kurve.
 */
export interface SeriesResponse {
  points: DayPoint[];
  n_points: number;
  range_from: string | null;
  range_to: string | null;
  error_code: string | null;
  station_id?: string | null;
  city?: string | null;
  skipped_points?: SkippedPoints | null;
}

export interface OverviewResponse {
  generated_at: string;
  data_version?: string;
  partial_errors?: Array<{ component: string; error_code: string }>;
  decide: DecisionResponse;
  stats_summary: StatsSummaryResponse;
  episodes: EpisodesResponse;
  day: DaySeriesResponse | null;
  error_code?: string | null;
}

export interface VehicleProfile {
  id: string;
  name: string;
  fuel: Fuel;
  liters: number;
  consumption: number;
  time_value_eur_h: number;
  speed_kmh: number;
  detour_mode: string;
  tank_capacity_l: number;
  created_at?: string;
  updated_at?: string;
}

export interface ProfilesResponse {
  profiles: VehicleProfile[];
  active: string | null;
  error_code?: string | null;
}

export interface Station {
  station_id: string;
  city: string;
  name: string;
  brand?: string;
  fuel?: Fuel;
  lat?: number | null;
  lon?: number | null;
  maps_url?: string | null;
  price: number | null;
  last_price?: number | null;
  observed_at: string | null;
  status?: string;
  fresh?: boolean;
  age_minutes?: number | null;
  dist_km?: number | null;
  detour_km?: number | null;
  implausible_price?: number | null;
  [key: string]: unknown;
}

export interface StationsResponse {
  generated_at: string;
  fuel: Fuel;
  city?: string | null;
  cities: string[];
  stations: Station[];
  anchors?: Record<string, { lat: number; lon: number }>;
  connection_error?: string | null;
  fresh_prices?: number;
  decision_ready?: boolean;
  calibrated?: boolean;
  error_code?: string | null;
}

export interface ForecastPoint {
  timestamp: string;
  q50: number | null;
  q025: number | null;
  q975: number | null;
  q10?: number | null;
  q90?: number | null;
  support_days?: number | null;
  supported?: boolean | null;
}

export interface ForecastResponse {
  generated_at?: string;
  published_at?: string | null;
  city?: string;
  station_id?: string;
  station_name?: string;
  fuel?: Fuel;
  origin?: string | null;
  last_observation?: string | null;
  stale?: boolean;
  model_age_hours?: number | null;
  points: ForecastPoint[];
  points_3d?: ForecastPoint[];
  points_7d?: ForecastPoint[];
  range_from?: string | null;
  range_to?: string | null;
  n_points?: number | null;
  n_days?: number | null;
  model_kind?: string | null;
  backtest_model_kind?: string | null;
  shared_draws?: boolean;
  day_pair?: boolean;
  bootstrap_samples?: number | null;
  bootstrap_mode?: string | null;
  law_floor?: string | null;
  law_floor_active?: boolean | null;
  pre_law_points_excluded?: number | null;
  law_rise_outside_noon?: number | null;
  beta?: number[] | null;
  ar_phi?: number[] | null;
  pava_pool_stats?: Record<string, unknown> | null;
  rolling_picp_7d?: Record<string, unknown> | null;
  metrics?: {
    points?: number;
    mae_ct?: number | null;
    mase?: number | null;
    picp95_pct?: number | null;
  } | null;
  calibrated?: boolean;
  decision_ready?: boolean;
  error_code?: string | null;
  [key: string]: unknown;
}

export interface HeatmapResponse {
  stale?: boolean;
  refreshing?: boolean;
  computed_at?: string | null;
  data_watermark?: string | null;
  window_days?: number;
  generated_at: string;
  city: string;
  fuel: Fuel;
  kind: "level" | "probability";
  weeks: number;
  station_id?: string | null;
  basis?: "overall" | "hour";
  days: string[];
  hours: number[];
  matrix: Array<Array<number | null>>;
  counts?: number[][];
  reference_counts?: number[][] | null;
  range_from?: string | null;
  range_to?: string | null;
  points?: number;
  stations?: number;
  law_floor?: string | null;
  points_before_law?: number | null;
  error_code?: string | null;
  detail?: string | null;
  reason?: string | null;
}

export interface EpisodesResponse {
  count: number;
  episodes: Array<Record<string, unknown>>;
  error_code?: string | null;
}

export interface AdviceDiaryEntry {
  snapshot_id: string;
  episode_id?: string;
  settled_at?: string | null;
  emitted_at?: string | null;
  action: DecisionAction | string;
  station_id?: string | null;
  station_name?: string | null;
  city?: string | null;
  fuel?: Fuel | string;
  window_start?: string | null;
  window_end?: string | null;
  price_then?: number | null;
  price_window?: number | null;
  outcome: "win" | "loss" | "tie" | "void" | string;
  void_reason?: string | null;
  regret_eur?: number | null;
  p_correct?: number | null;
  p_besser?: number | null;
  p_source?: string | null;
  decline_reason?: string | null;
  /** Phase 0 (Schema 8): stabiler Code zum Grund; `unknown` bei Altbestand, `null` bei echter Empfehlung. */
  decline_code?: string | null;
  liters?: number | null;
  intent?: string | null;
  [key: string]: unknown;
}

export interface AdviceDiaryResponse {
  generated_at: string;
  count: number;
  entries: AdviceDiaryEntry[];
  settled_total?: number;
  reason?: string | null;
  error_code?: string | null;
}

export interface CalibrationBin {
  lo?: number;
  hi?: number;
  p?: number | null;
  rate?: number | null;
  n?: number;
  predicted?: number | null;
  observed?: number | null;
  count?: number;
  label?: string;
  [key: string]: unknown;
}

export interface BacktestSummary {
  daysTrain?: number | null;
  daysEval?: number | null;
  decisionHour?: number | null;
  defaultEps?: number | null;
  defaultLiters?: number | null;
  litersSource?: string | null;
  days?: string[];
  stations?: Array<Record<string, unknown>>;
  stationScores?: Array<Record<string, unknown>>;
  totals?: {
    smart?: number | null;
    commit?: number | null;
    best?: number | null;
    regretEur?: number | null;
    n?: number;
    hitFreq?: number | null;
    pAvg?: number | null;
    potShare?: number | null;
    mae_ct?: number | null;
    mase?: number | null;
    picp_95?: number | null;
    [key: string]: unknown;
  };
  calibration?: CalibrationBin[];
  evalRows?: Record<string, Array<Record<string, unknown>>>;
  source?: string | null;
  published_at?: string | null;
  error_code?: string | null;
  [key: string]: unknown;
}

export interface ShadowStats {
  n?: number;
  unscored?: number;
  mean_p?: number | null;
  wait_paid_rate?: number | null;
  bias?: number | null;
  brier?: number | null;
  [key: string]: unknown;
}

export interface LiveAdviceStats {
  wins?: number | null;
  losses?: number | null;
  ties?: number | null;
  voids?: number | null;
  n_void?: number | null;
  n_void_all?: number | null;
  n?: number | null;
  n_pending?: number | null;
  brier?: number | null;
  brier_30d?: number | null;
  brier_all?: number | null;
  n_brier?: number | null;
  brier_score?: number | null;
  mae_ct?: number | null;
  provisional?: boolean;
  estimated_days_remaining?: number | null;
  gate_n?: number | null;
  gate_wins?: number | null;
  gate_hit_rate?: number | null;
  gate_brier?: number | null;
  gate_ref_base?: number | null;
  gate_ref_climate?: number | null;
  gate_reliability_slope?: number | null;
  gate_reliability_slope_ci?: [number, number] | number[] | null;
  gate_reliability_ok?: boolean;
  gate_bias?: number | null;
  gate_bias_ci?: [number, number] | number[] | null;
  gate_bias_ok?: boolean;
  gate_skill_diff?: number | null;
  gate_skill_diff_ci?: [number, number] | number[] | null;
  gate_skill_ok?: boolean;
  provenance_complete?: boolean;
  gate_provenance_complete?: boolean;
  statistical_verdict?: boolean;
  gate_status?: string | null;
  // A21-B5.4: Zwei-Stufen-Freigabe (raw / calibrated_early / calibrated) und
  // die ehrliche Aufteilung der Gate-Zeilen nach Herkunft.
  gate_stage?: string | null;
  gate_stage_label?: string | null;
  calibrated_early?: boolean;
  calibrated?: boolean;
  /** Wirksame Zahl unabhängiger Tage (Kish-Maß über Tagesblöcke). */
  gate_n_effective?: number | null;
  gate_max_day_share?: number | null;
  release_ready?: boolean;
  gate_n_live?: number | null;
  gate_n_replay?: number | null;
  replay_n?: number | null;
  replay_days?: number | null;
  gate_context_key?: string | null;
  gate_context?: Record<string, unknown>;
  gate_target_n?: number | null;
  gate_min_n?: number | null;
  min_recommendations?: number | null;
  hit_rate?: number | null;
  episodes_used_30d?: number | null;
  episodes_expired_30d?: number | null;
  episodes_open?: number | null;
  reliability?: CalibrationBin[];
  gate_reliability_bins?: CalibrationBin[];
  // Void-Gründe des Settlements (30 Tage / gesamt).
  void_reason_counts?: Record<string, number>;
  void_reason_counts_all?: Record<string, number>;
  // Phase 0 (Ledger-Schema 8): `no_advice` nach Ursache (decline_code) und
  // gebrochene Glieder der Freigabekette (blocking_reasons) je Vorkommen.
  no_advice_reason_counts?: Record<string, number>;
  no_advice_reason_counts_all?: Record<string, number>;
  /** Grauzone (40–60 %): keine Live-Empfehlung, im Schatten abgerechnet. Zählt nicht zum Gate. */
  gray_zone_shadow?: ShadowStats;
  gray_zone_shadow_all?: ShadowStats;
  no_advice_n?: number | null;
  no_advice_n_all?: number | null;
  release_block_counts?: Record<string, number>;
  release_block_counts_all?: Record<string, number>;
  release_blocked_n?: number | null;
  release_blocked_n_all?: number | null;
  release_block_unknown_n?: number | null;
  release_block_unknown_n_all?: number | null;
  [key: string]: unknown;
}

export interface StatsSummaryResponse {
  generated_at?: string;
  fuel?: Fuel;
  city?: string | null;
  regime?: string | null;
  backtest?: BacktestSummary;
  live_advice?: LiveAdviceStats;
  live?: LiveAdviceStats;
  advice?: LiveAdviceStats;
  quality_metrics?: {
    top3_hit_rate?: number | null;
    mase_sprungfrei?: number | null;
    picp_95?: number | null;
    brier_score?: number | null;
    mae_ct?: number | null;
    provisional?: boolean;
    cusum_drift?: { status?: string; max_cusum?: number | null; threshold?: number };
  };
  estimated_days_remaining?: number | null;
  live_phase?: {
    as_of?: string | null;
    stations?: number;
    good_complete_days?: number;
    best_complete_days?: number;
    required_complete_days?: number;
    days_missing?: number;
    complete?: boolean;
  } | null;
  calibrated?: boolean;
  gate_context?: Record<string, unknown> | null;
  gate_context_source?: string | null;
  decision_ready?: boolean;
  error_code?: string | null;
  [key: string]: unknown;
}

export interface SelectionStation {
  rank?: number;
  station_id: string;
  city: string;
  fuel: Fuel;
  name: string;
  brand?: string;
  coverage?: number | null;
  delta_ct: number | null;
  /** Separater EW-Punktschätzer für Regime/Ranking; kein EW-KI. */
  delta_ew_ct?: number | null;
  ci_lo: number | null;
  ci_hi: number | null;
  p_value?: number | null;
  q_value: number | null;
  significant?: boolean;
  avail?: number | null;
  best_hour?: number | null;
  vol_ct?: number | null;
  rank_std?: number | null;
  dist_km?: number | null;
  maps_url?: string | null;
  score?: number | null;
}

export interface SelectionResponse {
  generated_at?: string;
  fuel?: Fuel;
  city?: string | null;
  cities?: string[];
  count?: number;
  total_count?: number;
  stations: SelectionStation[];
  range_from?: string | null;
  range_to?: string | null;
  n_points?: number | null;
  n_days?: number | null;
  law_floor?: string | null;
  points_before_law?: number | null;
  error_code?: string | null;
  [key: string]: unknown;
}

export interface CollectorStatus {
  available: boolean;
  last_poll_at?: string | null;
  age_minutes?: number | null;
  fresh?: boolean;
  source?: string | null;
  error_code?: string | null;
  [key: string]: unknown;
}

export interface ReplayRunRecord {
  run_id?: string;
  status?: string;
  started_at?: string | null;
  finished_at?: string | null;
  duration_s?: number | null;
  from_date?: string | null;
  to_date?: string | null;
  fuel?: string;
  days_total?: number;
  days_ok?: number;
  days_error?: number;
  days_skipped?: number;
  days_archive?: number;
  skipped_days?: Array<Record<string, unknown>>;
  /** Entscheidungen je Lauf: ein Modell je Tag, mehrere Uhrzeiten. */
  decisions?: number;
  decision_hours?: string[];
  decisions_by_hour?: Record<string, Record<string, number>>;
  /** Vorhergesagt gegen eingetroffen je Kohorte und Uhrzeit. */
  calibration_by_hour?: Record<string, Record<string, { n?: number; mean_p?: number; hit_rate?: number; bias?: number }>>;
  gray_zone_shadow?: ShadowStats;
  evidence_by_mode?: Record<string, number>;
  calibrated_pass?: Record<string, number>;
  /** Teilausfälle ohne verlorenen Tag, z. B. ein nicht lesbares Archiv. */
  degraded?: string[];
  calibrated_errors?: Array<Record<string, unknown>>;
  decision_errors?: Array<Record<string, unknown>>;
  evidence_written?: number;
  evidence_skipped?: number;
  written?: number;
  skipped?: number;
  decline_reasons?: Record<string, number>;
  skip_reasons?: Record<string, number>;
  errors?: Array<Record<string, unknown>>;
  logs?: string[];
  [key: string]: unknown;
}

export interface JobStatus {
  state?: string;
  last_status?: string;
  last_error?: string | null;
  progress_pct?: number | null;
  current_step?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  last_success_at?: string | null;
  next_run_at?: string | null;
  error_code?: string | null;
  error_detail?: string | null;
  logs?: string[];
  runs?: ReplayRunRecord[];
  last_result?: Record<string, unknown> | null;
  /** A21-B5.5: Pause-Stand des Replay-Laufs (`running|pausing|paused|…`). */
  cursor?: string | null;
  done?: number | null;
  total?: number | null;
  paused_at?: string | null;
  pause_requested_at?: string | null;
  resumed_at?: string | null;
  /** Remote-Replay: Ziel-Worker dieses Laufs (QA U2/U4 — Anzeige im Labor). */
  target_worker_id?: string | null;
  worker_hostname?: string | null;
  progress?: {
    state?: string;
    phase?: string;
    phase_label?: string;
    step?: number;
    total?: number;
    label?: string;
    pct?: number;
    elapsed_s?: number;
    eta_s?: number;
    /** Ein pausierter Lauf ist angehalten, aber nicht beendet. */
    done?: boolean;
    message?: string;
  } | null;
  [key: string]: unknown;
}

export interface JobsResponse {
  generated_at?: string;
  jobs_enabled?: boolean;
  gui_job_start?: boolean;
  jobs?: Record<string, JobStatus>;
  error_code?: string | null;
}

export interface JobRunResponse {
  status: string;
  job?: string;
  retry_after?: number;
  error_code?: string;
}

/** Externer Rechen-Worker (Zero-Repo-Replay-Offloading), ``GET lab/workers``. */
export interface WorkerInfo {
  worker_id: string;
  hostname: string;
  os?: string | null;
  cpu_count?: number | null;
  recommended_workers?: number | null;
  status: "idle" | "busy" | "offline" | string;
  online?: boolean;
  active_job_id?: string | null;
  worker_version?: string | null;
  last_seen_at?: string | null;
  [key: string]: unknown;
}

export interface CohortDiagnoseResponse {
  generated_at: string;
  status: "ok" | "partial";
  errors: string[];
  read_only: true;
  markdown: string;
  cohort: { context_key: string; label: string; context: Record<string, unknown> };
  summary: { n: number; brier: number | null };
  cluster: Record<string, unknown>;
  out_of_fold: { status: string; verdict: string; methods: unknown[] };
  /** 0.95.0 Entkopplung: P-Definitionen je Zeile (raw/decoupled/kalibriert). */
  decision_probability?: {
    modes?: Record<string, number>;
    definitions?: {
      group: string;
      n: number;
      mean_p: number | null;
      mean_y: number | null;
      bias_y_minus_p: number | null;
      brier: number | null;
      brier_share: number | null;
    }[];
  };
}

export interface CausalDiagnoseResponse {
  status: "ready" | "running" | "complete" | "failed" | "unavailable";
  read_only: true;
  writes_runtime: false;
  started_at?: string | null;
  finished_at?: string | null;
  error_code?: string | null;
  detail?: string | null;
  progress?: {
    phase: "ready" | "starting" | "inputs" | "archive" | "score" | "compare" | "complete" | string;
    message: string;
    completed: number | null;
    total: number | null;
    percent: number | null;
    elapsed_seconds: number;
    estimated_remaining_seconds: number | null;
  };
  inputs: {
    available: boolean;
    error_code?: string;
    missing_inputs: string[];
  };
  result?: {
    run_kind: "same_source_paired_component_ablation";
    read_only: true;
    scope: string;
    selected_n: number | null;
    paired_n: number | null;
    coverage: Record<string, unknown>;
    coverage_reasons: Array<{ code: string; label: string; count: number }>;
    parity: Record<string, unknown>;
    pair: Record<string, unknown>;
    groups: Record<string, unknown>;
    ablations: Record<string, unknown>;
    ablation_coverage: Record<string, {
      eligible_n: number;
      scored_n: number;
      unscored_n: number;
      brier_available: boolean;
      reasons: Array<{ code: string; label: string; count: number }>;
    }>;
    execution: {
      mode: "parallel" | "serial" | "serial_fallback" | "unknown" | string;
      workers: number | null;
      groups_total: number | null;
    };
    interpretation: Record<string, unknown>;
  } | null;
}

export interface WorkersResponse {
  generated_at?: string;
  workers: WorkerInfo[];
  worker_version?: string;
  min_worker_version?: string | null;
  release_url?: string;
  downloads?: {
    windows?: string;
    linux?: string;
    windows_local?: string;
    linux_local?: string;
  };
}

// --- A5/C1 (0.90.0): Modellstand-Historie -----------------------------------

export interface ModelHistoryEntry {
  model_id: string | null;
  model_version: string | null;
  trained_at: string | null;
  origin: string;
  model_kind?: string | null;
  contract_id?: string | null;
  app_version?: string | null;
  legacy: boolean;
  metrics?: Record<string, unknown> | null;
}

export interface ModelHistoryGeneration {
  generation: string;
  published_at: string;
  origin: string;
  forecast_version?: number | null;
  calibrated?: boolean;
  decision_ready?: boolean;
  row_count: number;
}

export interface ModelHistoryResponse {
  generated_at?: string;
  models: ModelHistoryEntry[];
  generations: ModelHistoryGeneration[];
  error_code?: string | null;
}

export interface ModelHistoryPointsResponse {
  model_id?: string | null;
  generation?: string | null;
  points: ForecastPoint[];
  points_3d?: ForecastPoint[];
  points_7d?: ForecastPoint[];
  provenance?: Record<string, unknown>;
  error_code?: string | null;
}

export interface ModelHistoryCompareResponse {
  window: { from: string; to: string; n: number } | null;
  models: Array<{
    model_id: string;
    model_version?: string | null;
    trained_at?: string | null;
    origin?: string | null;
    mae_ct: number | null;
    rmse_ct: number | null;
    n: number;
  }>;
  delta: { mae_ct: number | null; rmse_ct: number | null };
  actual_source?: string;
  error_code?: string | null;
}
