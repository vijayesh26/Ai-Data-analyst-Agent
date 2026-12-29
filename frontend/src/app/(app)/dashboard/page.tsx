"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowRight, Database, FileSpreadsheet, MessageSquareText, Pin } from "lucide-react";
import { api } from "@/lib/api";
import type { Dataset, PinnedChart, ReportItem } from "@/lib/types";
import { EmptyState, ErrorBanner, LoadingSkeleton } from "@/components/States";
import { PlotlyChart } from "@/components/PlotlyChart";
import { formatBytes, formatDate } from "@/lib/utils";

export default function DashboardPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [charts, setCharts] = useState<PinnedChart[]>([]);
  const [reports, setReports] = useState<ReportItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const [ds, ch, rep] = await Promise.all([
        api.listDatasets(),
        api.listPinnedCharts(),
        api.listReports(),
      ]);
      setDatasets(ds);
      setCharts(ch);
      setReports(rep);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleDeleteChart = async (id: string) => {
    await api.deletePinnedChart(id);
    setCharts((prev) => prev.filter((c) => c.id !== id));
  };

  const totalRows = datasets.reduce((sum, d) => sum + d.row_count, 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Dashboard</h1>
          <p className="text-sm text-muted">
            Overview of your datasets, pinned visualizations, and exported reports
          </p>
        </div>
        <div className="flex gap-2">
          <Link href="/datasets" className="btn-secondary">
            <Database className="h-4 w-4" /> Upload data
          </Link>
          <Link href="/analyst" className="btn-primary">
            <MessageSquareText className="h-4 w-4" /> Ask AI Analyst
          </Link>
        </div>
      </div>

      {error && <ErrorBanner message={error} onDismiss={() => setError("")} />}

      {loading ? (
        <LoadingSkeleton rows={5} />
      ) : (
        <>
          {/* KPI strip */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="card p-5">
              <div className="flex items-center justify-between text-xs font-medium text-muted">
                <span>Datasets</span>
                <Database className="h-4 w-4 text-primary" />
              </div>
              <p className="mt-2 text-3xl font-bold">{datasets.length}</p>
            </div>
            <div className="card p-5">
              <div className="flex items-center justify-between text-xs font-medium text-muted">
                <span>Total Rows</span>
                <Database className="h-4 w-4 text-emerald-500" />
              </div>
              <p className="mt-2 text-3xl font-bold">{totalRows.toLocaleString()}</p>
            </div>
            <div className="card p-5">
              <div className="flex items-center justify-between text-xs font-medium text-muted">
                <span>Pinned Charts</span>
                <Pin className="h-4 w-4 text-amber-500" />
              </div>
              <p className="mt-2 text-3xl font-bold">{charts.length}</p>
            </div>
            <div className="card p-5">
              <div className="flex items-center justify-between text-xs font-medium text-muted">
                <span>Generated Reports</span>
                <FileSpreadsheet className="h-4 w-4 text-sky-500" />
              </div>
              <p className="mt-2 text-3xl font-bold">{reports.length}</p>
            </div>
          </div>

          {/* Pinned charts */}
          <section className="space-y-3">
            <h2 className="text-lg font-semibold">Pinned Charts</h2>
            {charts.length === 0 ? (
              <EmptyState
                title="No pinned charts yet"
                description="Generate a chart from any dataset or ask the AI Analyst a question, then click Pin to keep it here."
                action={
                  <Link href="/analyst" className="btn-primary">
                    Open AI Analyst
                  </Link>
                }
              />
            ) : (
              <div className="grid gap-4 lg:grid-cols-2">
                {charts.map((chart) => (
                  <PlotlyChart
                    key={chart.id}
                    spec={chart.plotly_spec}
                    title={chart.title}
                    onExportJson={() => void api.exportPinnedChartJson(chart.id, chart.title)}
                    onDelete={() => void handleDeleteChart(chart.id)}
                  />
                ))}
              </div>
            )}
          </section>

          {/* Recent datasets */}
          <section className="space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-semibold">Recent Datasets</h2>
              <Link href="/datasets" className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline">
                View all <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </div>
            {datasets.length === 0 ? (
              <EmptyState
                title="Upload your first dataset"
                description="Drag and drop a CSV or Excel file to inspect its schema, profile quality, and ask questions in plain English."
                action={
                  <Link href="/datasets" className="btn-primary">
                    Go to Datasets
                  </Link>
                }
              />
            ) : (
              <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
                {datasets.slice(0, 6).map((ds) => (
                  <Link key={ds.id} href={`/datasets/${ds.id}`} className="card block p-4 hover:border-primary/50">
                    <div className="flex items-start justify-between gap-2">
                      <h3 className="truncate text-sm font-semibold">{ds.name}</h3>
                      <span className="rounded bg-surface-elevated px-1.5 py-0.5 text-[10px] font-mono uppercase text-muted">
                        v{ds.active_version_number}
                      </span>
                    </div>
                    <p className="mt-1 truncate text-xs text-muted">{ds.original_filename}</p>
                    <div className="mt-3 flex items-center justify-between text-xs text-muted">
                      <span>
                        {ds.row_count.toLocaleString()} rows · {ds.column_count} cols
                      </span>
                      <span>{formatBytes(ds.file_size_bytes)}</span>
                    </div>
                    <p className="mt-1 text-[11px] text-muted">{formatDate(ds.updated_at)}</p>
                  </Link>
                ))}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
