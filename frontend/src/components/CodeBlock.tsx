"use client";

import { useState } from "react";
import { Check, Copy, Terminal } from "lucide-react";

export function CodeBlock({
  code,
  language = "sql",
  meta,
}: {
  code: string;
  language?: string;
  meta?: string;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="overflow-hidden rounded-lg border bg-slate-950 text-slate-100">
      <div className="flex items-center justify-between border-b border-slate-800 px-3 py-1.5 text-xs text-slate-400">
        <span className="inline-flex items-center gap-1.5 font-mono uppercase">
          <Terminal className="h-3.5 w-3.5 text-sky-400" />
          {language}
          {meta && <span className="ml-2 font-sans normal-case text-slate-500">{meta}</span>}
        </span>
        <button
          onClick={handleCopy}
          type="button"
          className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-slate-300 transition hover:bg-slate-800"
        >
          {copied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="overflow-x-auto p-3 font-mono text-xs leading-relaxed">
        <code>{code}</code>
      </pre>
    </div>
  );
}
