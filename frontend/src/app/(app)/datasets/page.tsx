"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Download, ExternalLink, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import type { Dataset } from "@/lib/types";
import { FileDropzone } from "@/components/FileDropzone";
import { EmptyState, ErrorBanner, LoadingSkeleton } from "@/components/States";
import { formatBytes, formatDate } from "@/lib/utils";

export default function DatasetsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");

  const load = async () => {
    setLoading(true);
    try {
      setDatasets(await api.listDatasets());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load datasets");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleUpload = async (file: File) => {
    setUploading(true);
    setError("");
    try {
      const ds = await api.uploadDataset(file);
      setDatasets((prev) => [ds, ...prev]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  };

  const handleDelete = async (id: string) => {
    if (!confirm("Delete this dataset and all its versions? This cannot be undone.")) return;
    try {
      await api.deleteDataset(id);
      setDatasets((prev) => prev.filter((d) => d.id !== id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Delete failed");
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Datasets</h1>
        <p className="text-sm text-muted">
          Upload CSV or Excel files. Original uploads are preserved read-only and versioned on every approved clean.
        </p>
      </div>

      <FileDropzone onFileSelected={handleUpload} uploading={uploading} />
      {error && <ErrorBanner message={error} onDismiss={() => setError("")} />}

      {loading ? (
        <LoadingSkeleton rows={4} />
      ) : datasets.length === 0 ? (
        <EmptyState
          title="No datasets uploaded yet"
          description="Drop a CSV or Excel workbook above to start profiling, cleaning, visualizing, and asking questions."
        />
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b bg-surface-elevated text-xs uppercase text-muted">
              <tr>
                <th className="px-4 py-3">Name</th>
                <th className="px-4 py-3">Format</th>
                <th className="px-4 py-3">Rows</th>
                <th className="px-4 py-3">Columns</th>
                <th className="px-4 py-3">Version</th>
                <th className="px-4 py-3">Size</th>
                <th className="px-4 py-3">Uploaded</th>
                <th className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {datasets.map((ds) => (
                <tr key={ds.id} className="hover:bg-surface-elevated/40">
                  <td className="px-4 py-3">
                    <Link href={`/datasets/${ds.id}`} className="font-semibold text-primary hover:underline">
                      {ds.name}
                    </Link>
                    <p className="text-xs text-muted">{ds.original_filename}</p>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs uppercase">{ds.file_format}</td>
                  <td className="px-4 py-3 font-mono text-xs">{ds.row_count.toLocaleString()}</td>
                  <td className="px-4 py-3 font-mono text-xs">{ds.column_count}</td>
                  <td className="px-4 py-3 font-mono text-xs">v{ds.active_version_number}</td>
                  <td className="px-4 py-3 text-xs text-muted">{formatBytes(ds.file_size_bytes)}</td>
                  <td className="px-4 py-3 text-xs text-muted">{formatDate(ds.created_at)}</td>
                  <td className="px-4 py-3">
                    <div className="flex items-center justify-end gap-1.5">
                      <Link href={`/datasets/${ds.id}`} className="btn-secondary !px-2.5 !py-1 text-xs">
                        <ExternalLink className="h-3.5 w-3.5" /> Open
                      </Link>
                      <button
                        onClick={() => void api.downloadOriginal(ds.id, ds.original_filename)}
                        className="btn-secondary !px-2 !py-1"
                        title="Download original immutable file"
                      >
                        <Download className="h-3.5 w-3.5" />
                      </button>
                      <button
                        onClick={() => void handleDelete(ds.id)}
                        className="rounded-lg border p-1.5 text-muted hover:border-red-500/40 hover:text-red-500"
                        title="Delete dataset"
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
    </div>
  );
}
