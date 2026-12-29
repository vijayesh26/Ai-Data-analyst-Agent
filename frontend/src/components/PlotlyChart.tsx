"use client";

import dynamic from "next/dynamic";
import { Download, Pin, Trash2 } from "lucide-react";
import type { PlotlySpec } from "@/lib/types";
import { useTheme } from "./ThemeProvider";

const Plot = dynamic(() => import("react-plotly.js"), {
  ssr: false,
  loading: () => <div className="h-[320px] w-full animate-pulse rounded-lg bg-surface-elevated" />,
});

export function PlotlyChart({
  spec,
  title,
  height = 340,
  onPin,
  onDelete,
  onExportJson,
}: {
  spec: PlotlySpec;
  title?: string;
  height?: number;
  onPin?: () => void;
  onDelete?: () => void;
  onExportJson?: () => void;
}) {
  const { theme } = useTheme();
  const isDark = theme === "dark";
  const textColor = isDark ? "#e2e8f0" : "#0f172a";
  const gridColor = isDark ? "rgba(148,163,184,0.16)" : "rgba(15,23,42,0.1)";

  const mergedLayout = {
    ...(spec.layout || {}),
    autosize: true,
    height,
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(0,0,0,0)",
    font: { color: textColor, family: "Inter, system-ui, sans-serif", size: 12 },
    xaxis: { ...((spec.layout?.xaxis as Record<string, unknown>) || {}), gridcolor: gridColor, color: textColor },
    yaxis: { ...((spec.layout?.yaxis as Record<string, unknown>) || {}), gridcolor: gridColor, color: textColor },
  };

  return (
    <div className="card overflow-hidden p-4">
      {(title || onPin || onDelete || onExportJson) && (
        <div className="mb-2 flex items-center justify-between gap-2">
          <h4 className="truncate text-sm font-semibold">{title || "Chart"}</h4>
          <div className="flex items-center gap-1.5">
            {onPin && (
              <button
                onClick={onPin}
                type="button"
                className="btn-secondary !px-2.5 !py-1 text-xs"
                title="Pin to Dashboard"
              >
                <Pin className="h-3.5 w-3.5" /> Pin
              </button>
            )}
            {onExportJson && (
              <button
                onClick={onExportJson}
                type="button"
                className="btn-secondary !px-2.5 !py-1 text-xs"
                title="Export JSON spec"
              >
                <Download className="h-3.5 w-3.5" /> JSON
              </button>
            )}
            {onDelete && (
              <button
                onClick={onDelete}
                type="button"
                className="inline-flex items-center justify-center rounded-lg border p-1.5 text-muted hover:border-red-500/40 hover:text-red-500"
                title="Remove pinned chart"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>
      )}
      <Plot
        data={spec.data as Plotly.Data[]}
        layout={mergedLayout as Partial<Plotly.Layout>}
        config={{
          responsive: true,
          displaylogo: false,
          toImageButtonOptions: { format: "png", filename: (title || "chart").replace(/\s+/g, "_"), scale: 2 },
        }}
        style={{ width: "100%", height: `${height}px` }}
        useResizeHandler
      />
    </div>
  );
}
