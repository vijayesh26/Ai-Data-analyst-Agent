"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  BarChart2,
  CheckCircle2,
  Download,
  History,
  MessageSquareText,
  Sparkles,
  Wand2,
} from "lucide-react";
import { api } from "@/lib/api";
import type {
  CleaningPlan,
  DataProfile,
  Dataset,
  DatasetPreview,
  DatasetVersion,
  InsightsResponse,
  PlotlySpec,
} from "@/lib/types";
import { DataTable } from "@/components/DataTable";
import { PlotlyChart } from "@/components/PlotlyChart";
import { ErrorBanner, LoadingSkeleton } from "@/components/States";
import { cn, formatDate } from "@/lib/utils";

type Tab = "preview" | "clean" | "insights" | "charts";

export default function DatasetDetailPage() {
  const params = useParams<{ id: string }>();
  const datasetId = params.id;

  const [tab, setTab] = useState<Tab>("preview");
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [versions, setVersions] = useState<DatasetVersion[]>([]);
  const [preview, setPreview] = useState<DatasetPreview | null>(null);
  const [profile, setProfile] = useState<DataProfile | null>(null);
  const [plan, setPlan] = useState<CleaningPlan | null>(null);
  const [selectedOpIds, setSelectedOpIds] = useState<Set<string>>(new Set());
  const [insights, setInsights] = useState<InsightsResponse | null>(null);

  const [chartType, setChartType] = useState("auto");
  const [xCol, setXCol] = useState("");
  const [yCol, setYCol] = useState("");
  const [agg, setAgg] = useState("sum");
  const [generatedChart, setGeneratedChart] = useState<(PlotlySpec & { chart_type: string; source_code: string }) | null>(null);
  const [chartMessage, setChartMessage] = useState("");

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadBase = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [ds, vers, prev] = await Promise.all([
        api.getDataset(datasetId),
        api.getVersions(datasetId),
        api.previewDataset(datasetId, 0, 50),
      ]);
      setDataset(ds);
      setVersions(vers);
      setPreview(prev);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load dataset");
    } finally {
      setLoading(false);
    }
  }, [datasetId]);

  useEffect(() => {
    void loadBase();
  }, [loadBase]);

  useEffect(() => {
    if (!dataset) return;
    if (tab === "clean" && !profile) {
      api.getProfile(datasetId).then(setProfile).catch((e) => setError(e.message));
      api
        .listCleaningPlans(datasetId)
        .then((plans) => {
          const proposed = plans.find((p) => p.status === "proposed");
          if (proposed) {
            setPlan(proposed);
            setSelectedOpIds(new Set(proposed.operations.filter((o) => o.selected).map((o) => o.id)));
          }
        })
        .catch(() => {});
    }
    if (tab === "insights" && !insights) {
      api.getInsights(datasetId, 3).then(setInsights).catch((e) => setError(e.message));
    }
  }, [tab, dataset, datasetId, profile, insights]);

  const handleProposePlan = async () => {
    setBusy(true);
    setError("");
    try {
      const p = await api.createCleaningPlan(datasetId);
      setPlan(p);
      setSelectedOpIds(new Set(p.operations.filter((o) => o.selected).map((o) => o.id)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not generate cleaning plan");
    } finally {
      setBusy(false);
    }
  };

  const handleApprovePlan = async () => {
    if (!plan || selectedOpIds.size === 0) return;
    setBusy(true);
    setError("");
    try {
      const applied = await api.approveCleaningPlan(datasetId, plan.id, Array.from(selectedOpIds));
      setPlan(applied);
      setProfile(null);
      setInsights(null);
      await loadBase();
      setProfile(await api.getProfile(datasetId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to apply cleaning plan");
    } finally {
      setBusy(false);
    }
  };

  const handleRevert = async (versionNumber: number) => {
    setBusy(true);
    try {
      await api.revertVersion(datasetId, versionNumber);
      setProfile(null);
      setInsights(null);
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Revert failed");
    } finally {
      setBusy(false);
    }
  };

  const handleGenerateChart = async () => {
    setBusy(true);
    setError("");
    setChartMessage("");
    try {
      const spec = await api.generateChart({
        dataset_id: datasetId,
        x_column: xCol || undefined,
        y_column: yCol || undefined,
        aggregation: agg,
        chart_type: chartType,
      });
      setGeneratedChart(spec);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Chart generation failed");
    } finally {
      setBusy(false);
    }
  };

  const handlePinChart = async () => {
    if (!generatedChart || !dataset) return;
    const title = (generatedChart.layout?.title as { text?: string })?.text || `${dataset.name} Chart`;
    await api.pinChart({
      dataset_id: datasetId,
      title,
      chart_type: generatedChart.chart_type,
      plotly_spec: { data: generatedChart.data, layout: generatedChart.layout },
      source_code: generatedChart.source_code,
    });
    setChartMessage("Chart pinned to Dashboard!");
  };

  if (loading) return <LoadingSkeleton rows={6} />;
  if (!dataset) return <ErrorBanner message={error || "Dataset not found"} />;

  const tabs: Array<{ id: Tab; label: string; icon: React.ComponentType<{ className?: string }> }> = [
    { id: "preview", label: "Preview & Schema", icon: History },
    { id: "clean", label: "Profile & Clean", icon: Wand2 },
    { id: "insights", label: "Insights & Forecast", icon: Sparkles },
    { id: "charts", label: "Chart Builder", icon: BarChart2 },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link href="/datasets" className="mb-2 inline-flex items-center gap-1 text-xs text-muted hover:text-text">
            <ArrowLeft className="h-3.5 w-3.5" /> Back to Datasets
          </Link>
          <div className="flex items-center gap-2.5">
            <h1 className="text-2xl font-bold tracking-tight">{dataset.name}</h1>
            <span className="rounded-md bg-primary/10 px-2 py-0.5 font-mono text-xs font-semibold text-primary">
              v{dataset.active_version_number}
            </span>
          </div>
          <p className="text-sm text-muted">
            {dataset.row_count.toLocaleString()} rows · {dataset.column_count} columns ·{" "}
            {dataset.original_filename}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            onClick={() => void api.downloadOriginal(dataset.id, dataset.original_filename)}
            className="btn-secondary"
          >
            <Download className="h-4 w-4" /> Original File
          </button>
          <Link href={`/analyst?dataset=${dataset.id}`} className="btn-primary">
            <MessageSquareText className="h-4 w-4" /> Ask AI Analyst
          </Link>
        </div>
      </div>

      {error && <ErrorBanner message={error} onDismiss={() => setError("")} />}

      {/* Tab Bar */}
      <div className="flex flex-wrap gap-1 border-b pb-2">
        {tabs.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            onClick={() => setTab(id)}
            className={cn(
              "inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition",
              tab === id ? "bg-primary text-white" : "text-muted hover:bg-surface-elevated hover:text-text"
            )}
          >
            <Icon className="h-4 w-4" /> {label}
          </button>
        ))}
      </div>

      {/* Preview & Schema */}
      {tab === "preview" && preview && (
        <div className="space-y-6">
          <section className="space-y-2">
            <h2 className="text-base font-semibold">Detected Schema</h2>
            <div className="card overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b bg-surface-elevated text-muted">
                  <tr>
                    <th className="px-3 py-2">Column</th>
                    <th className="px-3 py-2">Inferred Type</th>
                    <th className="px-3 py-2">Dtype</th>
                    <th className="px-3 py-2">Nulls</th>
                    <th className="px-3 py-2">Unique</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {dataset.schema_json.map((col) => (
                    <tr key={col.name}>
                      <td className="px-3 py-2 font-mono font-semibold">{col.name}</td>
                      <td className="px-3 py-2">
                        <span className="rounded bg-surface-elevated px-2 py-0.5 font-mono capitalize">
                          {col.inferred_type}
                        </span>
                      </td>
                      <td className="px-3 py-2 font-mono text-muted">{col.dtype}</td>
                      <td className="px-3 py-2">{col.null_count}</td>
                      <td className="px-3 py-2">{col.unique_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="space-y-2">
            <h2 className="text-base font-semibold">
              Data Preview (first {preview.rows.length} of {preview.total_rows.toLocaleString()} rows)
            </h2>
            <DataTable columns={preview.columns} rows={preview.rows} maxRows={50} />
          </section>

          <section className="space-y-2">
            <h2 className="text-base font-semibold">Version History</h2>
            <div className="space-y-2">
              {versions.map((v) => (
                <div key={v.id} className="card flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
                  <div>
                    <span className="font-mono font-semibold">v{v.version_number}</span>{" "}
                    <span className="text-muted">· {v.summary}</span>
                    <p className="text-xs text-muted">
                      {v.row_count.toLocaleString()} rows · {formatDate(v.created_at)}
                    </p>
                  </div>
                  {v.version_number === dataset.active_version_number ? (
                    <span className="rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-500">
                      Active
                    </span>
                  ) : (
                    <button
                      disabled={busy}
                      onClick={() => void handleRevert(v.version_number)}
                      className="btn-secondary !px-3 !py-1 text-xs"
                    >
                      Set Active
                    </button>
                  )}
                </div>
              ))}
            </div>
          </section>
        </div>
      )}

      {/* Profile & Clean */}
      {tab === "clean" && (
        <div className="space-y-6">
          {!profile ? (
            <LoadingSkeleton rows={4} />
          ) : (
            <>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="card p-4">
                  <p className="text-xs text-muted">Quality Score</p>
                  <p className="mt-1 text-2xl font-bold">{profile.quality_score} / 100</p>
                </div>
                <div className="card p-4">
                  <p className="text-xs text-muted">Completeness</p>
                  <p className="mt-1 text-2xl font-bold">{profile.completeness_pct}%</p>
                </div>
                <div className="card p-4">
                  <p className="text-xs text-muted">Missing Cells</p>
                  <p className="mt-1 text-2xl font-bold">{profile.total_missing_cells.toLocaleString()}</p>
                </div>
                <div className="card p-4">
                  <p className="text-xs text-muted">Duplicate Rows</p>
                  <p className="mt-1 text-2xl font-bold">{profile.duplicate_rows.toLocaleString()}</p>
                </div>
              </div>

              <div className="card space-y-4 p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-base font-semibold">Automated Cleaning Plan</h2>
                    <p className="text-xs text-muted">
                      Review and approve individual changes. Your original upload is never modified.
                    </p>
                  </div>
                  <button disabled={busy} onClick={handleProposePlan} className="btn-primary">
                    <Wand2 className="h-4 w-4" />
                    {busy ? "Working..." : "Propose Cleaning Plan"}
                  </button>
                </div>

                {plan && plan.status === "proposed" && (
                  <div className="space-y-3 border-t pt-4">
                    {plan.operations.length === 0 ? (
                      <p className="flex items-center gap-2 text-sm text-emerald-500">
                        <CheckCircle2 className="h-4 w-4" /> Your dataset looks clean! No issues detected.
                      </p>
                    ) : (
                      <>
                        {plan.operations.map((op) => {
                          const checked = selectedOpIds.has(op.id);
                          return (
                            <label
                              key={op.id}
                              className="flex cursor-pointer items-start gap-3 rounded-lg border p-3 hover:bg-surface-elevated/40"
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() =>
                                  setSelectedOpIds((prev) => {
                                    const next = new Set(prev);
                                    if (next.has(op.id)) next.delete(op.id);
                                    else next.add(op.id);
                                    return next;
                                  })
                                }
                                className="mt-1"
                              />
                              <div className="text-sm">
                                <p className="font-semibold">
                                  <span className="font-mono text-xs text-primary">{op.type}</span>
                                  {op.column ? ` · ${op.column}` : ""}
                                </p>
                                <p className="text-xs text-muted">{op.reason}</p>
                                <p className="mt-0.5 text-[11px] text-emerald-600 dark:text-emerald-400">
                                  Impact: {op.estimated_impact}
                                </p>
                              </div>
                            </label>
                          );
                        })}
                        <div className="flex justify-end gap-2">
                          <button
                            disabled={busy}
                            onClick={async () => {
                              await api.rejectCleaningPlan(datasetId, plan.id);
                              setPlan(null);
                            }}
                            className="btn-secondary"
                          >
                            Reject Plan
                          </button>
                          <button
                            disabled={busy || selectedOpIds.size === 0}
                            onClick={handleApprovePlan}
                            className="btn-primary"
                          >
                            <CheckCircle2 className="h-4 w-4" />
                            Approve &amp; Create New Version ({selectedOpIds.size})
                          </button>
                        </div>
                      </>
                    )}
                  </div>
                )}

                {plan && plan.status === "applied" && (
                  <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-sm text-emerald-600 dark:text-emerald-400">
                    Cleaning plan applied! Created version <strong>v{plan.result_version}</strong>. Original file preserved intact.
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      )}

      {/* Insights & Forecast */}
      {tab === "insights" && (
        <div className="space-y-6">
          {!insights ? (
            <LoadingSkeleton rows={5} />
          ) : (
            <>
              <div className="card space-y-2 p-5">
                <h2 className="text-base font-semibold">Key Highlights</h2>
                {insights.highlights.length === 0 ? (
                  <p className="text-sm text-muted">No strong automated patterns detected.</p>
                ) : (
                  <ul className="list-disc space-y-1.5 pl-5 text-sm">
                    {insights.highlights.map((h, i) => (
                      <li key={i}>{h}</li>
                    ))}
                  </ul>
                )}
              </div>

              {insights.correlations.length > 0 && (
                <div className="card overflow-x-auto p-5">
                  <h2 className="mb-3 text-base font-semibold">Correlations (Pearson &amp; Spearman)</h2>
                  <table className="w-full text-left text-xs">
                    <thead className="border-b bg-surface-elevated text-muted">
                      <tr>
                        <th className="px-3 py-2">Pair</th>
                        <th className="px-3 py-2">Pearson r</th>
                        <th className="px-3 py-2">Spearman r</th>
                        <th className="px-3 py-2">p-value</th>
                        <th className="px-3 py-2">Interpretation</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {insights.correlations.map((c, i) => (
                        <tr key={i}>
                          <td className="px-3 py-2 font-mono font-semibold">
                            {c.column_a} × {c.column_b}
                          </td>
                          <td className="px-3 py-2 font-mono">{c.pearson_r}</td>
                          <td className="px-3 py-2 font-mono">{c.spearman_r}</td>
                          <td className="px-3 py-2 font-mono">{c.p_value}</td>
                          <td className="px-3 py-2 text-muted">{c.interpretation}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {insights.forecasts.map((fc) => (
                <div key={fc.metric} className="card space-y-2 p-5">
                  <h2 className="text-base font-semibold">Forecast: {fc.metric}</h2>
                  <p className="text-xs text-muted">
                    {fc.method} · R² = {fc.r_squared}
                  </p>
                  <DataTable
                    columns={["period", "predicted", "lower_95", "upper_95"]}
                    rows={fc.forecast as unknown as Record<string, unknown>[]}
                  />
                </div>
              ))}

              <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-xs text-amber-700 dark:text-amber-300">
                <p className="mb-1.5 flex items-center gap-1.5 font-semibold">
                  <AlertTriangle className="h-4 w-4" /> Limitations &amp; Assumptions
                </p>
                <ul className="list-disc space-y-1 pl-5">
                  {insights.limitations.map((lim, i) => (
                    <li key={i}>{lim}</li>
                  ))}
                </ul>
              </div>
            </>
          )}
        </div>
      )}

      {/* Chart Builder */}
      {tab === "charts" && (
        <div className="space-y-4">
          <div className="card grid gap-3 p-4 sm:grid-cols-2 lg:grid-cols-5">
            <div>
              <label className="mb-1 block text-xs text-muted">Chart type</label>
              <select className="input" value={chartType} onChange={(e) => setChartType(e.target.value)}>
                <option value="auto">Auto</option>
                <option value="bar">Bar</option>
                <option value="line">Line</option>
                <option value="scatter">Scatter</option>
                <option value="histogram">Histogram</option>
                <option value="box">Box</option>
                <option value="pie">Pie / Donut</option>
                <option value="heatmap">Correlation Heatmap</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-muted">X Column</label>
              <select className="input" value={xCol} onChange={(e) => setXCol(e.target.value)}>
                <option value="">Auto-select</option>
                {dataset.schema_json.map((c) => (
                  <option key={c.name} value={c.name}>
                    {c.name} ({c.inferred_type})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-muted">Y Column</label>
              <select className="input" value={yCol} onChange={(e) => setYCol(e.target.value)}>
                <option value="">Auto-select</option>
                {dataset.schema_json.map((c) => (
                  <option key={c.name} value={c.name}>
                    {c.name} ({c.inferred_type})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-muted">Aggregation</label>
              <select className="input" value={agg} onChange={(e) => setAgg(e.target.value)}>
                <option value="sum">Sum</option>
                <option value="mean">Mean</option>
                <option value="median">Median</option>
                <option value="count">Count</option>
                <option value="min">Min</option>
                <option value="max">Max</option>
              </select>
            </div>
            <div className="flex items-end">
              <button disabled={busy} onClick={handleGenerateChart} className="btn-primary w-full">
                {busy ? "Building..." : "Generate Chart"}
              </button>
            </div>
          </div>

          {chartMessage && <p className="text-xs font-medium text-emerald-500">{chartMessage}</p>}
          {generatedChart && (
            <PlotlyChart
              spec={generatedChart}
              title={(generatedChart.layout?.title as { text?: string })?.text || "Generated Chart"}
              height={400}
              onPin={handlePinChart}
            />
          )}
        </div>
      )}
    </div>
  );
}
