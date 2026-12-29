"use client";

import { useEffect, useState } from "react";
import { Download, FileSpreadsheet, FileText, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import type { AnalysisSession, Dataset, ReportItem } from "@/lib/types";
import { EmptyState, ErrorBanner, LoadingSkeleton } from "@/components/States";
import { formatBytes, formatDate } from "@/lib/utils";

export default function ReportsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [sessions, setSessions] = useState<AnalysisSession[]>([]);
  const [reports, setReports] = useState<ReportItem[]>([]);
  const [datasetId, setDatasetId] = useState("");
  const [sessionId, setSessionId] = useState("");
  const [title, setTitle] = useState("Executive Analytics Report");
  const [format, setFormat] = useState<"pdf" | "xlsx">("pdf");
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");

  const load = async () => {
    setLoading(true);
    try {
      const [ds, sess, reps] = await Promise.all([
        api.listDatasets(),
        api.listSessions(),
        api.listReports(),
      ]);
      setDatasets(ds);
      setSessions(sess);
      setReports(reps);
      if (ds.length > 0 && !datasetId) setDatasetId(ds[0].id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load reports");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleGenerate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!datasetId) return;
    setCreating(true);
    setError("");
    try {
      const rep = await api.createReport({
        dataset_id: datasetId,
        session_id: sessionId || null,
        title: title.trim() || "Analytics Report",
        report_format: format,
      });
      setReports((prev) => [rep, ...prev]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate report");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Reports &amp; History</h1>
        <p className="text-sm text-muted">
          Export reproducible PDF and multi-sheet Excel reports including data profiles, insights, limitations, and executed SQL/Python logs.
        </p>
      </div>

      {error && <ErrorBanner message={error} onDismiss={() => setError("")} />}

      {loading ? (
        <LoadingSkeleton rows={4} />
      ) : (
        <>
          <form onSubmit={handleGenerate} className="card grid gap-3 p-5 sm:grid-cols-2 lg:grid-cols-5">
            <div>
              <label className="mb-1 block text-xs text-muted">Dataset</label>
              <select className="input" value={datasetId} onChange={(e) => setDatasetId(e.target.value)}>
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-muted">Include Chat Session</label>
              <select className="input" value={sessionId} onChange={(e) => setSessionId(e.target.value)}>
                <option value="">None (Profile + Insights)</option>
                {sessions
                  .filter((s) => s.dataset_id === datasetId)
                  .map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.title}
                    </option>
                  ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-muted">Report Title</label>
              <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} required />
            </div>
            <div>
              <label className="mb-1 block text-xs text-muted">Format</label>
              <select className="input" value={format} onChange={(e) => setFormat(e.target.value as "pdf" | "xlsx")}>
                <option value="pdf">PDF Report (.pdf)</option>
                <option value="xlsx">Excel Workbook (.xlsx)</option>
              </select>
            </div>
            <div className="flex items-end">
              <button type="submit" disabled={creating || !datasetId} className="btn-primary w-full">
                {creating ? "Generating..." : "Generate Report"}
              </button>
            </div>
          </form>

          {reports.length === 0 ? (
            <EmptyState
              title="No reports exported yet"
              description="Generate a PDF or Excel workbook above to download and share your verified analysis."
            />
          ) : (
            <div className="card overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b bg-surface-elevated text-xs uppercase text-muted">
                  <tr>
                    <th className="px-4 py-3">Title</th>
                    <th className="px-4 py-3">Format</th>
                    <th className="px-4 py-3">Status</th>
                    <th className="px-4 py-3">Size</th>
                    <th className="px-4 py-3">Created</th>
                    <th className="px-4 py-3 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {reports.map((rep) => (
                    <tr key={rep.id} className="hover:bg-surface-elevated/40">
                      <td className="px-4 py-3 font-medium">
                        <span className="inline-flex items-center gap-2">
                          {rep.report_format === "pdf" ? (
                            <FileText className="h-4 w-4 text-red-500" />
                          ) : (
                            <FileSpreadsheet className="h-4 w-4 text-emerald-500" />
                          )}
                          {rep.title}
                        </span>
                      </td>
                      <td className="px-4 py-3 font-mono text-xs uppercase">{rep.report_format}</td>
                      <td className="px-4 py-3 text-xs capitalize">{rep.status}</td>
                      <td className="px-4 py-3 text-xs text-muted">{formatBytes(rep.file_size_bytes)}</td>
                      <td className="px-4 py-3 text-xs text-muted">{formatDate(rep.created_at)}</td>
                      <td className="px-4 py-3">
                        <div className="flex items-center justify-end gap-1.5">
                          <button
                            disabled={rep.status !== "ready"}
                            onClick={() =>
                              void api.downloadReport(
                                rep.id,
                                `${rep.title.replace(/\s+/g, "_")}.${rep.report_format}`
                              )
                            }
                            className="btn-secondary !px-2.5 !py-1 text-xs"
                          >
                            <Download className="h-3.5 w-3.5" /> Download
                          </button>
                          <button
                            onClick={async () => {
                              await api.deleteReport(rep.id);
                              setReports((prev) => prev.filter((r) => r.id !== rep.id));
                            }}
                            className="rounded-lg border p-1.5 text-muted hover:border-red-500/40 hover:text-red-500"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}
