import type {
  AnalysisMessage,
  AnalysisSession,
  CleaningPlan,
  DataProfile,
  Dataset,
  DatasetPreview,
  DatasetVersion,
  InsightsResponse,
  PinnedChart,
  PlotlySpec,
  ReportItem,
  SystemReadiness,
  TokenResponse,
  User,
} from "./types";

interface AndroidBridge {
  saveBase64File: (base64: string, filename: string, mimeType: string) => boolean;
}

declare global {
  interface Window {
    AndroidBridge?: AndroidBridge;
  }
}

export function getApiBase(): string {
  const envUrl = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (envUrl) {
    return envUrl.replace(/\/$/, "");
  }
  if (typeof window !== "undefined" && window.location.hostname) {
    const protocol = window.location.protocol === "https:" ? "https:" : "http:";
    return `${protocol}//${window.location.hostname}:8000/api/v1`;
  }
  return "http://localhost:8000/api/v1";
}

const ACCESS_KEY = "analyst_access_token";
const REFRESH_KEY = "analyst_refresh_token";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem(ACCESS_KEY);
}

export function setTokens(access: string, refresh: string): void {
  if (typeof window === "undefined") return;
  localStorage.setItem(ACCESS_KEY, access);
  localStorage.setItem(REFRESH_KEY, refresh);
}

export function clearTokens(): void {
  if (typeof window === "undefined") return;
  localStorage.removeItem(ACCESS_KEY);
  localStorage.removeItem(REFRESH_KEY);
}

async function tryRefreshToken(): Promise<string | null> {
  if (typeof window === "undefined") return null;
  const refresh = localStorage.getItem(REFRESH_KEY);
  if (!refresh) return null;
  const res = await fetch(`${getApiBase()}/auth/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: refresh }),
  });
  if (!res.ok) {
    clearTokens();
    return null;
  }
  const data = (await res.json()) as TokenResponse;
  setTokens(data.access_token, data.refresh_token);
  return data.access_token;
}

async function request<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  const token = getStoredToken();
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (!(init.body instanceof FormData) && !headers.has("Content-Type") && init.body) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`${getApiBase()}${path}`, { ...init, headers });

  if (res.status === 401 && retry && !path.startsWith("/auth/login") && !path.startsWith("/auth/refresh")) {
    const renewed = await tryRefreshToken();
    if (renewed) {
      return request<T>(path, init, false);
    }
  }

  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const payload = await res.json();
      message = payload.detail || message;
    } catch {
      // Keep default message
    }
    throw new ApiError(res.status, message);
  }

  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

async function downloadBlob(path: string, filename: string): Promise<void> {
  const token = getStoredToken();
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${getApiBase()}${path}`, { headers });
  if (!res.ok) {
    throw new ApiError(res.status, `Download failed (${res.status})`);
  }
  const blob = await res.blob();
  if (typeof window !== "undefined" && window.AndroidBridge?.saveBase64File) {
    const dataUrl = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("Failed to read downloaded file"));
      reader.readAsDataURL(blob);
    });
    const base64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : dataUrl;
    const saved = window.AndroidBridge.saveBase64File(
      base64,
      filename,
      blob.type || "application/octet-stream"
    );
    if (!saved) {
      throw new ApiError(500, "Could not save file to Downloads on Android.");
    }
    return;
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export const api = {
  // System
  ready: () => request<SystemReadiness>("/system/ready"),

  // Auth
  register: (body: { email: string; full_name: string; password: string }) =>
    request<TokenResponse>("/auth/register", { method: "POST", body: JSON.stringify(body) }),
  login: (body: { email: string; password: string }) =>
    request<TokenResponse>("/auth/login", { method: "POST", body: JSON.stringify(body) }),
  logout: () => {
    const refresh = typeof window !== "undefined" ? localStorage.getItem(REFRESH_KEY) : null;
    if (!refresh) return Promise.resolve();
    return request<void>("/auth/logout", { method: "POST", body: JSON.stringify({ refresh_token: refresh }) });
  },
  me: () => request<User>("/auth/me"),
  listUsers: () => request<User[]>("/auth/users"),
  updateUserRole: (userId: string, role: "admin" | "analyst" | "viewer") =>
    request<User>(`/auth/users/${userId}/role`, { method: "PATCH", body: JSON.stringify({ role }) }),

  // Datasets
  listDatasets: () => request<Dataset[]>("/datasets"),
  getDataset: (id: string) => request<Dataset>(`/datasets/${id}`),
  getVersions: (id: string) => request<DatasetVersion[]>(`/datasets/${id}/versions`),
  previewDataset: (id: string, offset = 0, limit = 50, version?: number) => {
    const q = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    if (version) q.set("version_number", String(version));
    return request<DatasetPreview>(`/datasets/${id}/preview?${q.toString()}`);
  },
  uploadDataset: (file: File, name?: string, description?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (name) form.append("name", name);
    if (description) form.append("description", description);
    return request<Dataset>("/datasets/upload", { method: "POST", body: form });
  },
  deleteDataset: (id: string) => request<void>(`/datasets/${id}`, { method: "DELETE" }),
  downloadOriginal: (id: string, filename: string) => downloadBlob(`/datasets/${id}/download-original`, filename),

  // Profiling & Cleaning
  getProfile: (datasetId: string) => request<DataProfile>(`/datasets/${datasetId}/cleaning/profile`),
  createCleaningPlan: (datasetId: string) =>
    request<CleaningPlan>(`/datasets/${datasetId}/cleaning/plans`, { method: "POST" }),
  listCleaningPlans: (datasetId: string) => request<CleaningPlan[]>(`/datasets/${datasetId}/cleaning/plans`),
  approveCleaningPlan: (datasetId: string, planId: string, approvedIds: string[]) =>
    request<CleaningPlan>(`/datasets/${datasetId}/cleaning/plans/${planId}/approve`, {
      method: "POST",
      body: JSON.stringify({ approved_operation_ids: approvedIds }),
    }),
  rejectCleaningPlan: (datasetId: string, planId: string) =>
    request<CleaningPlan>(`/datasets/${datasetId}/cleaning/plans/${planId}/reject`, { method: "POST" }),
  revertVersion: (datasetId: string, versionNumber: number) =>
    request<Dataset>(`/datasets/${datasetId}/cleaning/revert`, {
      method: "POST",
      body: JSON.stringify({ version_number: versionNumber }),
    }),

  // Analysis Agent
  listSessions: (datasetId?: string) =>
    request<AnalysisSession[]>(`/analysis/sessions${datasetId ? `?dataset_id=${datasetId}` : ""}`),
  createSession: (datasetId: string, title = "New Analysis") =>
    request<AnalysisSession>("/analysis/sessions", {
      method: "POST",
      body: JSON.stringify({ dataset_id: datasetId, title }),
    }),
  getSession: (sessionId: string) => request<AnalysisSession>(`/analysis/sessions/${sessionId}`),
  deleteSession: (sessionId: string) => request<void>(`/analysis/sessions/${sessionId}`, { method: "DELETE" }),
  askQuestion: (sessionId: string, question: string, clarificationChoice?: string) =>
    request<AnalysisMessage>(`/analysis/sessions/${sessionId}/ask`, {
      method: "POST",
      body: JSON.stringify({ question, clarification_choice: clarificationChoice }),
    }),

  // Charts & Dashboard
  generateChart: (body: {
    dataset_id: string;
    x_column?: string;
    y_column?: string;
    aggregation?: string;
    chart_type?: string;
    color_column?: string;
  }) => request<PlotlySpec & { chart_type: string; source_code: string }>("/charts/generate", {
    method: "POST",
    body: JSON.stringify(body),
  }),
  listPinnedCharts: (datasetId?: string) =>
    request<PinnedChart[]>(`/charts/pinned${datasetId ? `?dataset_id=${datasetId}` : ""}`),
  pinChart: (body: {
    dataset_id: string;
    title: string;
    description?: string;
    chart_type: string;
    plotly_spec: PlotlySpec;
    source_code?: string;
  }) => request<PinnedChart>("/charts/pinned", { method: "POST", body: JSON.stringify(body) }),
  deletePinnedChart: (id: string) => request<void>(`/charts/pinned/${id}`, { method: "DELETE" }),
  exportPinnedChartJson: (id: string, title: string) =>
    downloadBlob(`/charts/pinned/${id}/export-json`, `${title.replace(/\s+/g, "_")}.json`),

  // Insights
  getInsights: (datasetId: string, forecastPeriods = 3) =>
    request<InsightsResponse>(`/datasets/${datasetId}/insights?forecast_periods=${forecastPeriods}`),

  // Reports
  listReports: () => request<ReportItem[]>("/reports"),
  createReport: (body: {
    dataset_id: string;
    session_id?: string | null;
    title: string;
    report_format: "pdf" | "xlsx";
    run_async?: boolean;
  }) => request<ReportItem>("/reports", { method: "POST", body: JSON.stringify(body) }),
  deleteReport: (id: string) => request<void>(`/reports/${id}`, { method: "DELETE" }),
  downloadReport: (id: string, filename: string) => downloadBlob(`/reports/${id}/download`, filename),
};
