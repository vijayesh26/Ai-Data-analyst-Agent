"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronUp, MessageSquarePlus, Send, ShieldCheck, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import type { AnalysisMessage, AnalysisSession, Dataset } from "@/lib/types";
import { CodeBlock } from "@/components/CodeBlock";
import { DataTable } from "@/components/DataTable";
import { PlotlyChart } from "@/components/PlotlyChart";
import { EmptyState, ErrorBanner, LoadingSkeleton } from "@/components/States";
import { cn } from "@/lib/utils";

function AnalystWorkspace() {
  const searchParams = useSearchParams();
  const initialDatasetId = searchParams.get("dataset") || "";

  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [selectedDatasetId, setSelectedDatasetId] = useState(initialDatasetId);
  const [sessions, setSessions] = useState<AnalysisSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<AnalysisMessage[]>([]);
  const [question, setQuestion] = useState("");
  const [expandedCode, setExpandedCode] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(true);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");

  const loadInit = useCallback(async () => {
    setLoading(true);
    try {
      const ds = await api.listDatasets();
      setDatasets(ds);
      const chosen = initialDatasetId || ds[0]?.id || "";
      setSelectedDatasetId(chosen);
      const sess = await api.listSessions();
      setSessions(sess);
      if (sess.length > 0 && !activeSessionId) {
        setActiveSessionId(sess[0].id);
        const detail = await api.getSession(sess[0].id);
        setMessages(detail.messages || []);
        setSelectedDatasetId(detail.dataset_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load analyst workspace");
    } finally {
      setLoading(false);
    }
  }, [initialDatasetId, activeSessionId]);

  useEffect(() => {
    void loadInit();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const selectSession = async (session: AnalysisSession) => {
    setActiveSessionId(session.id);
    setSelectedDatasetId(session.dataset_id);
    const detail = await api.getSession(session.id);
    setMessages(detail.messages || []);
  };

  const handleNewSession = async () => {
    if (!selectedDatasetId) return;
    const sess = await api.createSession(selectedDatasetId, "New Analysis");
    setSessions((prev) => [sess, ...prev]);
    setActiveSessionId(sess.id);
    setMessages([]);
  };

  const handleAsk = async (text?: string, clarificationChoice?: string) => {
    const q = (text ?? question).trim();
    if (!q || !selectedDatasetId) return;
    setAsking(true);
    setError("");
    try {
      let sessId = activeSessionId;
      if (!sessId) {
        const created = await api.createSession(selectedDatasetId, q.slice(0, 80));
        setSessions((prev) => [created, ...prev]);
        setActiveSessionId(created.id);
        sessId = created.id;
      }
      const userPlaceholder: AnalysisMessage = {
        id: `temp-${Date.now()}`,
        session_id: sessId,
        role: "user",
        status: "completed",
        content: clarificationChoice ? `${q} [${clarificationChoice}]` : q,
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, userPlaceholder]);
      setQuestion("");

      const reply = await api.askQuestion(sessId, q, clarificationChoice);
      setMessages((prev) => [...prev, reply]);
      setSessions(await api.listSessions());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Agent request failed");
    } finally {
      setAsking(false);
    }
  };

  const toggleCode = (id: string) => {
    setExpandedCode((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handlePinFromMessage = async (msg: AnalysisMessage) => {
    if (!msg.chart_spec || !selectedDatasetId) return;
    await api.pinChart({
      dataset_id: selectedDatasetId,
      title: (msg.chart_spec.layout?.title as { text?: string })?.text || "Analysis Chart",
      chart_type: msg.chart_spec.chart_type || "bar",
      plotly_spec: msg.chart_spec,
      source_code: msg.executed_code || undefined,
    });
    setToast("Pinned chart to Dashboard!");
    setTimeout(() => setToast(""), 2500);
  };

  if (loading) return <LoadingSkeleton rows={6} />;
  if (datasets.length === 0) {
    return (
      <EmptyState
        title="Upload a dataset first"
        description="Go to Datasets and upload a CSV or Excel file before asking the AI Data Analyst questions."
      />
    );
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[260px_1fr]">
      {/* History Sidebar */}
      <aside className="card flex max-h-[78vh] flex-col gap-3 p-3">
        <div>
          <label className="mb-1 block text-[11px] font-medium text-muted">Active Dataset</label>
          <select
            className="input !py-1.5 text-xs"
            value={selectedDatasetId}
            onChange={(e) => {
              setSelectedDatasetId(e.target.value);
              setActiveSessionId(null);
              setMessages([]);
            }}
          >
            {datasets.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} (v{d.active_version_number})
              </option>
            ))}
          </select>
        </div>

        <button onClick={handleNewSession} className="btn-primary w-full !py-1.5 text-xs">
          <MessageSquarePlus className="h-3.5 w-3.5" /> New Chat
        </button>

        <div className="flex-1 space-y-1 overflow-y-auto">
          {sessions.map((s) => (
            <div
              key={s.id}
              onClick={() => void selectSession(s)}
              className={cn(
                "group flex cursor-pointer items-center justify-between gap-1 rounded-lg px-2.5 py-2 text-xs transition",
                activeSessionId === s.id
                  ? "bg-primary/10 font-medium text-primary"
                  : "text-muted hover:bg-surface-elevated hover:text-text"
              )}
            >
              <span className="truncate">{s.title}</span>
              <button
                onClick={async (e) => {
                  e.stopPropagation();
                  await api.deleteSession(s.id);
                  setSessions((prev) => prev.filter((x) => x.id !== s.id));
                  if (activeSessionId === s.id) {
                    setActiveSessionId(null);
                    setMessages([]);
                  }
                }}
                className="opacity-0 transition hover:text-red-500 group-hover:opacity-100"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>
      </aside>

      {/* Chat Area */}
      <section className="card flex min-h-[75vh] min-w-0 flex-col">
        <header className="flex items-center justify-between border-b px-4 py-3">
          <div>
            <h1 className="text-base font-semibold">AI Data Analyst</h1>
            <p className="flex items-center gap-1.5 text-xs text-muted">
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-500" />
              Every number comes from executed SQL/Python inside an isolated no-network sandbox
            </p>
          </div>
          {toast && <span className="text-xs font-medium text-emerald-500">{toast}</span>}
        </header>

        <div className="min-w-0 flex-1 space-y-4 overflow-y-auto p-4">
          {error && <ErrorBanner message={error} onDismiss={() => setError("")} />}
          {messages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center py-12 text-center">
              <p className="text-sm font-semibold">Ask anything about your data in plain English</p>
              <div className="mt-4 flex flex-wrap justify-center gap-2">
                {[
                  "How many rows are in this dataset?",
                  "Summarize missing values per column",
                  "Show monthly trend",
                  "Find correlations between numeric columns",
                ].map((prompt) => (
                  <button
                    key={prompt}
                    onClick={() => void handleAsk(prompt)}
                    className="btn-secondary !py-1.5 text-xs"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((m) => (
              <div
                key={m.id}
                className={cn(
                  "rounded-xl border p-4 text-sm",
                  m.role === "user"
                    ? "ml-auto max-w-2xl border-primary/30 bg-primary/10"
                    : "max-w-4xl bg-surface-elevated/40"
                )}
              >
                <div className="mb-1.5 flex items-center justify-between gap-2 text-[11px] font-medium text-muted">
                  <span className="uppercase">{m.role === "user" ? "You" : `Analyst (${m.provider_used || "local"})`}</span>
                  {m.execution_meta && typeof m.execution_meta.execution_ms === "number" && (
                    <span className="font-mono">{String(m.execution_meta.execution_ms)} ms · verified</span>
                  )}
                </div>

                <div className="whitespace-pre-wrap leading-relaxed">{m.content}</div>

                {/* Clarification choices */}
                {m.status === "needs_clarification" && m.clarification_options && (
                  <div className="mt-3 flex flex-wrap gap-2">
                    {m.clarification_options.map((opt) => (
                      <button
                        key={opt}
                        onClick={() => void handleAsk(opt)}
                        className="btn-secondary !py-1.5 text-xs text-primary"
                      >
                        {opt}
                      </button>
                    ))}
                  </div>
                )}

                {/* Auto-generated Plotly chart */}
                {m.chart_spec && (
                  <div className="mt-4">
                    <PlotlyChart
                      spec={m.chart_spec}
                      title={(m.chart_spec.layout?.title as { text?: string })?.text || "Result Chart"}
                      height={300}
                      onPin={() => void handlePinFromMessage(m)}
                    />
                  </div>
                )}

                {/* Result table */}
                {m.result_table && m.result_table.rows.length > 0 && (
                  <div className="mt-4">
                    <DataTable columns={m.result_table.columns} rows={m.result_table.rows} maxRows={50} />
                  </div>
                )}

                {/* Expandable executed SQL / Python code */}
                {m.executed_code && (
                  <div className="mt-3">
                    <button
                      onClick={() => toggleCode(m.id)}
                      className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline"
                    >
                      {expandedCode.has(m.id) ? (
                        <ChevronUp className="h-3.5 w-3.5" />
                      ) : (
                        <ChevronDown className="h-3.5 w-3.5" />
                      )}
                      {expandedCode.has(m.id) ? "Hide" : "Show"} executed {m.code_language?.toUpperCase()} code
                    </button>
                    {expandedCode.has(m.id) && (
                      <div className="mt-2">
                        <CodeBlock code={m.executed_code} language={m.code_language || "sql"} meta={m.plan || undefined} />
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))
          )}
          {asking && (
            <div className="flex items-center gap-2 text-xs text-muted">
              <div className="h-4 w-4 animate-spin rounded-full border-2 border-primary border-t-transparent" />
              Planning, running code in isolated sandbox, verifying output...
            </div>
          )}
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void handleAsk();
          }}
          className="flex gap-2 border-t p-3"
        >
          <input
            className="input flex-1"
            placeholder="Ask a question about your data (e.g. 'Total revenue by region' or 'Monthly trend')..."
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            disabled={asking}
          />
          <button type="submit" disabled={asking || !question.trim()} className="btn-primary">
            <Send className="h-4 w-4" /> Ask
          </button>
        </form>
      </section>
    </div>
  );
}

export default function AnalystPage() {
  return (
    <Suspense fallback={<LoadingSkeleton rows={6} />}>
      <AnalystWorkspace />
    </Suspense>
  );
}
