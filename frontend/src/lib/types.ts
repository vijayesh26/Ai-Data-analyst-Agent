export interface User {
  id: string;
  email: string;
  full_name: string;
  role: "admin" | "analyst" | "viewer";
  is_active: boolean;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

export interface ColumnSchema {
  name: string;
  raw_name: string;
  dtype: string;
  inferred_type: string;
  nullable: boolean;
  null_count: number;
  unique_count: number;
  sample_values: unknown[];
}

export interface Dataset {
  id: string;
  name: string;
  description: string;
  original_filename: string;
  file_format: string;
  file_size_bytes: number;
  checksum_sha256: string;
  active_version_number: number;
  row_count: number;
  column_count: number;
  schema_json: ColumnSchema[];
  status: string;
  created_at: string;
  updated_at: string;
}

export interface DatasetVersion {
  id: string;
  version_number: number;
  row_count: number;
  column_count: number;
  summary: string;
  applied_operations: Record<string, unknown>[];
  created_at: string;
}

export interface DatasetPreview {
  dataset_id: string;
  version_number: number;
  columns: string[];
  rows: Record<string, unknown>[];
  total_rows: number;
  offset: number;
  limit: number;
}

export interface DataProfile {
  dataset_id: string;
  version_number: number;
  row_count: number;
  column_count: number;
  duplicate_rows: number;
  total_missing_cells: number;
  completeness_pct: number;
  memory_bytes: number;
  quality_score: number;
  outlier_summary: Array<{
    column: string;
    iqr_outliers: number;
    zscore_outliers: number;
    lower_bound: number;
    upper_bound: number;
  }>;
  columns: Array<{
    name: string;
    dtype: string;
    inferred_type: string;
    missing_count: number;
    missing_pct: number;
    unique_count: number;
    whitespace_issues: number;
    outliers_iqr_count: number;
    outliers_zscore_count: number;
    type_fix_suggestion?: { target_type: string; match_rate: number; note: string } | null;
    stats: Record<string, unknown>;
  }>;
}

export interface CleaningOperation {
  id: string;
  type: string;
  column: string | null;
  params: Record<string, unknown>;
  reason: string;
  estimated_impact: string;
  selected: boolean;
}

export interface CleaningPlan {
  id: string;
  dataset_id: string;
  source_version: number;
  status: "proposed" | "applied" | "rejected";
  profile_snapshot: DataProfile;
  operations: CleaningOperation[];
  result_version?: number | null;
  applied_summary?: Record<string, unknown> | null;
  created_at: string;
  applied_at?: string | null;
}

export interface PlotlySpec {
  chart_type?: string;
  data: Record<string, unknown>[];
  layout: Record<string, unknown>;
  source_code?: string;
}

export interface ResultTable {
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  truncated: boolean;
}

export interface AnalysisMessage {
  id: string;
  session_id: string;
  role: "user" | "assistant";
  status: "completed" | "needs_clarification" | "error";
  content: string;
  plan?: string | null;
  code_language?: string | null;
  executed_code?: string | null;
  result_table?: ResultTable | null;
  chart_spec?: PlotlySpec | null;
  execution_meta?: Record<string, unknown> | null;
  clarification_options?: string[] | null;
  provider_used?: string | null;
  dataset_version?: number | null;
  created_at: string;
}

export interface AnalysisSession {
  id: string;
  dataset_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages?: AnalysisMessage[];
}

export interface PinnedChart {
  id: string;
  dataset_id: string;
  title: string;
  description: string;
  chart_type: string;
  plotly_spec: PlotlySpec;
  source_code?: string | null;
  position: number;
  created_at: string;
}

export interface InsightsResponse {
  dataset_id: string;
  version_number: number;
  row_count: number;
  highlights: string[];
  trends: Array<{
    date_column: string;
    metric: string;
    grain: string;
    direction: string;
    slope_per_period: number;
    r_squared: number;
    p_value: number;
    statistically_significant: boolean;
    pct_change_first_to_last: number | null;
    series: Array<{ period: string; value: number }>;
  }>;
  correlations: Array<{
    column_a: string;
    column_b: string;
    pearson_r: number;
    spearman_r: number;
    p_value: number;
    interpretation: string;
  }>;
  anomalies: Array<{
    column: string;
    iqr_anomaly_count: number;
    anomaly_pct: number;
    lower_bound: number;
    upper_bound: number;
  }>;
  forecasts: Array<{
    metric: string;
    method: string;
    r_squared: number;
    forecast: Array<{ period: string; predicted: number; lower_95: number; upper_95: number }>;
  }>;
  limitations: string[];
}

export interface ReportItem {
  id: string;
  dataset_id: string;
  session_id?: string | null;
  title: string;
  report_format: "pdf" | "xlsx";
  status: "pending" | "ready" | "failed";
  file_size_bytes?: number | null;
  error_message?: string | null;
  job_id?: string | null;
  created_at: string;
}

export interface SystemReadiness {
  status: string;
  database: string;
  redis: string;
  llm_provider_configured: string;
  llm_provider_effective: string;
  sandbox_mode: string;
  version: string;
}
