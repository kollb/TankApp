export type Fuel = "e10" | "e5" | "diesel";
export type DecisionAction = "refuel_now" | "wait" | "no_advice";

export interface ApiErrorPayload {
  error_code?: string;
  detail?: string;
  message?: string;
}

export interface HealthResponse {
  app?: string;
  version?: string | null;
  commit?: string | null;
  generated_at?: string | null;
  polling_error?: string | null;
  station_count?: number;
  city_options?: Array<{ value: string; label: string }>;
  prices?: { fetched_at?: string | null; [key: string]: unknown };
  collector?: CollectorStatus;
  jobs?: Record<string, JobStatus>;
  alarms?: Array<{ code: string; severity: "error" | "warn"; message: string }>;
  personal_data?: { read_protected?: boolean; [key: string]: unknown };
  performance?: Record<string, unknown>;
  backup_status?: string | null;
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
  net_eur?: number | null;
  p_worth?: number | null;
  ref_price_fresh?: boolean;
  price_fresh?: boolean;
  maps_url?: string | null;
  [key: string]: unknown;
}

export interface DecisionTank {
  range_km?: number | null;
  reserve_range_km?: number | null;
  state?: string | null;
  tank_percent?: number | null;
  tank_capacity_l?: number | null;
  used_liters?: number | null;
  quantity_mode?: string | null;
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
  blocking_reasons?: string[];
  regime_notice?: { active?: boolean; message?: string; [key: string]: unknown } | null;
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
  min: number;
  max: number;
  median: number;
  q25?: number;
  q75?: number;
  days?: number;
  [key: string]: unknown;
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

export interface SeriesResponse {
  points: DayPoint[];
  n_points: number;
  range_from: string | null;
  range_to: string | null;
  error_code: string | null;
}

export interface OverviewResponse {
  generated_at: string;
  data_version?: string;
  partial_errors?: Array<{ component: string; error_code: string }>;
  decide: DecisionResponse;
  fills: FillsResponse;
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
}

export interface FillRecord {
  id: string;
  station_id: string;
  station_name?: string;
  tanked_at?: string | null;
  liters: number;
  price_paid: number;
  fuel: Fuel;
  voided?: boolean;
  [key: string]: unknown;
}

export interface FillsResponse {
  generated_at?: string;
  count: number;
  fills: FillRecord[];
  error_code?: string | null;
}

export interface BalanceRow {
  key: string;
  fills: number;
  liters: number;
  total_eur: number;
  saved_eur: number;
  saved_verified_eur?: number;
  baseline_eur: number;
  [key: string]: unknown;
}

export interface FillsSummaryResponse {
  generated_at?: string;
  n_fills_total: number;
  months: BalanceRow[];
  years: BalanceRow[];
  overall: BalanceRow & { n_without_date?: number; saved_pct: number | null };
  error_code?: string | null;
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

export interface LiveAdviceStats {
  wins?: number | null;
  losses?: number | null;
  ties?: number | null;
  voids?: number | null;
  n?: number | null;
  brier?: number | null;
  n_brier?: number | null;
  gate_status?: string | null;
  gate_context_key?: string | null;
  gate_context?: Record<string, unknown>;
  gate_target_n?: number | null;
  reliability?: CalibrationBin[];
  gate_reliability_bins?: CalibrationBin[];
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
  wallet?: Record<string, unknown>;
  quality_metrics?: {
    top3_hit_rate?: number | null;
    mase_sprungfrei?: number | null;
    picp_95?: number | null;
    cusum_drift?: { status?: string; max_cusum?: number | null; threshold?: number };
  };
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

export interface JobStatus {
  state?: string;
  started_at?: string | null;
  finished_at?: string | null;
  error_code?: string | null;
  [key: string]: unknown;
}
