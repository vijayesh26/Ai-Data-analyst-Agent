"use client";

import { useRef, useState } from "react";
import { UploadCloud } from "lucide-react";
import { cn } from "@/lib/utils";

export function FileDropzone({
  onFileSelected,
  uploading = false,
}: {
  onFileSelected: (file: File) => void;
  uploading?: boolean;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    const file = e.dataTransfer.files?.[0];
    if (file) onFileSelected(file);
  };

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={handleDrop}
      onClick={() => !uploading && inputRef.current?.click()}
      className={cn(
        "card flex cursor-pointer flex-col items-center justify-center border-2 border-dashed px-6 py-10 text-center transition",
        dragging ? "border-primary bg-primary/5" : "hover:border-primary/60 hover:bg-surface-elevated/40",
        uploading && "pointer-events-none opacity-60"
      )}
    >
      <input
        ref={inputRef}
        type="file"
        accept=".csv,.xlsx,.xls"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) onFileSelected(f);
          e.target.value = "";
        }}
      />
      <div className="mb-3 rounded-full bg-primary/10 p-3 text-primary">
        <UploadCloud className="h-7 w-7" />
      </div>
      <p className="text-sm font-semibold">
        {uploading ? "Uploading and analyzing schema..." : "Drop CSV or Excel file here, or click to browse"}
      </p>
      <p className="mt-1 text-xs text-muted">Supports .csv, .xlsx, .xls · Up to 50 MB · Original file kept immutable</p>
    </div>
  );
}
