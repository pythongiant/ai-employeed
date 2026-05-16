"use client";

import { useCallback, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";

const FALLBACK_MERCHANT = "demo_merchant";

function uniqueSorted(values: string[]): string[] {
  return Array.from(new Set(values.filter(Boolean))).sort();
}

type Finding = {
  sku: string;
  orders: number;
  avg_revenue_inr: number;
  avg_cogs_estimate_inr: number;
  avg_shipping_cost_inr: number;
  avg_contribution_margin_inr: number;
  linked_spend_inr: number;
  recommendation: string;
};

type Summary = {
  flagged_skus: number;
  total_estimated_negative_margin_inr: number;
  top_finding: Finding | null;
};

type AgentRun = {
  merchant_id: string;
  lookback_days: number;
  trigger: string;
  run_at: string;
  findings: Finding[];
  summary: Summary;
};

type ChatAudit = {
  cited_sources: string[];
  uncited_numbers: string[];
  invalid_citations: string[];
};

type ToolTraceEntry = {
  step: number;
  tool: string;
  args: Record<string, unknown>;
  rows_returned: number;
  error: string | null;
};

type ChatResponse = {
  answer: string;
  raw_answer: string;
  audit: ChatAudit;
  tool_trace: ToolTraceEntry[];
};

type Mode = "findings" | "chat";

const inr = (n: number) =>
  `₹${Math.round(n).toLocaleString("en-IN")}`;

export default function Page() {
  const [mode, setMode] = useState<Mode>("findings");
  const [merchants, setMerchants] = useState<string[]>([FALLBACK_MERCHANT]);
  const [merchantId, setMerchantId] = useState(FALLBACK_MERCHANT);

  const refreshMerchants = useCallback(async () => {
    try {
      const r = await fetch("/api/merchants");
      if (!r.ok) return;
      const data: { merchants: string[] } = await r.json();
      const merged = uniqueSorted([...data.merchants, FALLBACK_MERCHANT]);
      setMerchants(merged);
      setMerchantId((current) => (merged.includes(current) ? current : merged[0]));
    } catch {
      // Backend not up yet — keep the fallback so the select is still usable.
    }
  }, []);

  useEffect(() => {
    refreshMerchants();
  }, [refreshMerchants]);

  return (
    <main className="mx-auto max-w-5xl px-6 py-10">
      <header className="mb-6 flex items-baseline justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">AI Employees</h1>
          <p className="text-sm text-muted">
            Margin Bleed agent and grounded chat over the unified event store.
          </p>
        </div>
        <label className="flex items-center gap-2 text-xs text-muted">
          merchant
          <select
            value={merchantId}
            onChange={(e) => setMerchantId(e.target.value)}
            className="w-44 rounded-md border border-edge bg-ink px-3 py-1.5 font-mono text-sm text-white outline-none focus:border-muted"
          >
            {merchants.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
        </label>
      </header>

      <ModePills mode={mode} onChange={setMode} />

      {mode === "findings" ? (
        <FindingsPanel merchantId={merchantId} onIngested={refreshMerchants} />
      ) : (
        <ChatPanel merchantId={merchantId} />
      )}
    </main>
  );
}

function ModePills({ mode, onChange }: { mode: Mode; onChange: (m: Mode) => void }) {
  const Pill = ({ id, label }: { id: Mode; label: string }) => {
    const active = mode === id;
    return (
      <button
        onClick={() => onChange(id)}
        className={
          "rounded-full px-4 py-1.5 text-sm transition-colors " +
          (active
            ? "bg-white text-ink"
            : "border border-edge bg-panel text-muted hover:text-white")
        }
      >
        {label}
      </button>
    );
  };
  return (
    <div className="mb-5 flex items-center gap-2">
      <Pill id="findings" label="Margin Bleed" />
      <Pill id="chat" label="Chat" />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Margin Bleed panel
// ---------------------------------------------------------------------------

function FindingsPanel({
  merchantId,
  onIngested,
}: {
  merchantId: string;
  onIngested?: () => void;
}) {
  const [lookback, setLookback] = useState(60);
  const [run, setRun] = useState<AgentRun | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function runAgent() {
    setError(null);
    setLoading(true);
    try {
      const ingestRes = await fetch("/api/ingest", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ merchant_id: merchantId }),
      });
      if (ingestRes.ok) onIngested?.();
      const res = await fetch("/api/agent/margin-bleed", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ merchant_id: merchantId, lookback_days: lookback }),
      });
      if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
      setRun(await res.json());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  return (
    <>
      <section className="mb-6 rounded-lg border border-edge bg-panel p-4">
        <div className="flex flex-wrap items-end gap-4">
          <label className="flex flex-col gap-1 text-xs text-muted">
            lookback_days
            <input
              type="number"
              min={1}
              max={365}
              value={lookback}
              onChange={(e) => setLookback(parseInt(e.target.value || "0", 10))}
              className="w-28 rounded-md border border-edge bg-ink px-3 py-1.5 font-mono text-sm text-white outline-none focus:border-muted"
            />
          </label>
          {run && (
            <span className="font-mono text-xs text-muted">
              run @ {new Date(run.run_at).toLocaleString()}
            </span>
          )}
          <button
            onClick={runAgent}
            disabled={loading || !merchantId}
            className="ml-auto rounded-md bg-white px-4 py-1.5 text-sm font-medium text-ink disabled:opacity-40"
          >
            {loading ? "Running…" : "Run agent"}
          </button>
        </div>
      </section>

      {error && <ErrorBox message={error} />}

      {run && (
        <>
          <SummaryStrip summary={run.summary} lookbackDays={run.lookback_days} />
          {run.findings.length === 0 ? (
            <div className="rounded-md border border-edge bg-panel p-6 text-sm text-muted">
              No SKUs flagged in the last {run.lookback_days} days.
            </div>
          ) : (
            <div className="space-y-3">
              {run.findings.map((f) => (
                <FindingCard key={f.sku} f={f} />
              ))}
            </div>
          )}
        </>
      )}

      {!run && !loading && (
        <EmptyHint>
          Click <span className="font-mono text-white">Run agent</span> to ingest
          fixtures and surface margin-bleeding SKUs.
        </EmptyHint>
      )}
    </>
  );
}

function SummaryStrip({
  summary,
  lookbackDays,
}: {
  summary: Summary;
  lookbackDays: number;
}) {
  return (
    <div className="mb-4 grid grid-cols-3 gap-3">
      <Stat label="Flagged SKUs" value={summary.flagged_skus.toString()} />
      <Stat
        label={`Est. negative margin (last ${lookbackDays}d)`}
        value={inr(summary.total_estimated_negative_margin_inr)}
        tone={summary.total_estimated_negative_margin_inr > 0 ? "danger" : "ok"}
      />
      <Stat
        label="Top offender"
        value={summary.top_finding?.sku ?? "—"}
        tone={summary.top_finding ? "warn" : undefined}
      />
    </div>
  );
}

function Stat({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: "danger" | "warn" | "ok";
}) {
  const color =
    tone === "danger" ? "text-danger" : tone === "warn" ? "text-warn" : tone === "ok" ? "text-ok" : "text-white";
  return (
    <div className="rounded-lg border border-edge bg-panel p-4">
      <div className="text-xs text-muted">{label}</div>
      <div className={`mt-1 font-mono text-xl ${color}`}>{value}</div>
    </div>
  );
}

function FindingCard({ f }: { f: Finding }) {
  const cm = f.avg_contribution_margin_inr;
  return (
    <article className="rounded-lg border border-edge bg-panel p-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <h2 className="font-mono text-lg font-semibold text-white">{f.sku}</h2>
            <span className="rounded-full border border-danger/40 bg-danger/10 px-2 py-0.5 text-xs text-danger">
              margin-negative
            </span>
            <span className="text-xs text-muted">{f.orders} orders</span>
          </div>
          <p className="mt-2 text-sm text-muted">{f.recommendation}</p>
        </div>
        <div className="text-right">
          <div className="text-xs text-muted">avg contribution margin</div>
          <div className="font-mono text-2xl text-danger">{inr(cm)}</div>
        </div>
      </div>

      <div className="mt-4 grid grid-cols-2 gap-x-6 gap-y-2 border-t border-edge pt-4 font-mono text-sm sm:grid-cols-4">
        <MathRow label="avg revenue" value={inr(f.avg_revenue_inr)} />
        <MathRow label="− avg COGS" value={inr(f.avg_cogs_estimate_inr)} negative />
        <MathRow label="− avg shipping" value={inr(f.avg_shipping_cost_inr)} negative />
        <MathRow label="linked ad spend" value={inr(f.linked_spend_inr)} muted />
      </div>
    </article>
  );
}

function MathRow({
  label,
  value,
  negative,
  muted,
}: {
  label: string;
  value: string;
  negative?: boolean;
  muted?: boolean;
}) {
  return (
    <div>
      <div className="text-xs text-muted">{label}</div>
      <div className={negative ? "text-warn" : muted ? "text-muted" : "text-white"}>
        {value}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Chat panel
// ---------------------------------------------------------------------------

const SAMPLE_QUESTIONS = [
  "Which SKU is losing money once shipping is included?",
  "How much ad spend went to SKUs with negative contribution margin?",
  "What is revenue by SKU in the last 30 days?",
];

function ChatPanel({ merchantId }: { merchantId: string }) {
  const [question, setQuestion] = useState("");
  const [resp, setResp] = useState<ChatResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function ask(q: string) {
    if (!q.trim()) return;
    setError(null);
    setLoading(true);
    setResp(null);
    try {
      const r = await fetch("/api/chat", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ merchant_id: merchantId, question: q }),
      });
      if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
      setResp(await r.json());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  return (
    <>
      <section className="mb-4 rounded-lg border border-edge bg-panel p-4">
        <textarea
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask a grounded question about this merchant's events…"
          rows={3}
          className="w-full resize-none rounded-md border border-edge bg-ink px-3 py-2 text-sm text-white outline-none focus:border-muted"
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) ask(question);
          }}
        />
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {SAMPLE_QUESTIONS.map((q) => (
            <button
              key={q}
              onClick={() => setQuestion(q)}
              className="rounded-full border border-edge bg-ink px-3 py-1 text-xs text-muted hover:text-white"
            >
              {q}
            </button>
          ))}
          <button
            onClick={() => ask(question)}
            disabled={loading || !question.trim() || !merchantId}
            className="ml-auto rounded-md bg-white px-4 py-1.5 text-sm font-medium text-ink disabled:opacity-40"
          >
            {loading ? "Asking…" : "Ask (⌘↵)"}
          </button>
        </div>
      </section>

      {error && <ErrorBox message={error} />}

      {resp && <ChatAnswer resp={resp} />}

      {!resp && !loading && !error && (
        <EmptyHint>
          Pick a sample or type a question. Numbers in the answer must cite a
          row the model actually pulled — anything that can&apos;t cite gets
          redacted to <span className="font-mono">[uncited:…]</span>.
        </EmptyHint>
      )}
    </>
  );
}

function ChatAnswer({ resp }: { resp: ChatResponse }) {
  const { audit } = resp;
  const clean = audit.uncited_numbers.length === 0 && audit.invalid_citations.length === 0;
  return (
    <div className="space-y-3">
      <article className="rounded-lg border border-edge bg-panel p-5">
        <div className="mb-2 flex items-center gap-2">
          <h2 className="text-sm font-semibold text-white">Answer</h2>
          <span
            className={
              "rounded-full px-2 py-0.5 text-xs " +
              (clean
                ? "border border-ok/40 bg-ok/10 text-ok"
                : "border border-warn/40 bg-warn/10 text-warn")
            }
          >
            {clean ? "all numbers cited" : "audit flagged claims"}
          </span>
        </div>
        {resp.answer ? (
          <div className="prose prose-sm prose-invert max-w-none prose-p:my-2 prose-ul:my-2 prose-li:my-0 prose-code:rounded prose-code:bg-ink prose-code:px-1 prose-code:py-0.5 prose-code:text-warn prose-code:before:content-none prose-code:after:content-none prose-pre:bg-ink prose-pre:border prose-pre:border-edge">
            <ReactMarkdown>{resp.answer}</ReactMarkdown>
          </div>
        ) : (
          <p className="text-sm text-muted">(empty)</p>
        )}
      </article>

      <AuditPanel audit={audit} />
      <TraceList trace={resp.tool_trace} />

      {resp.raw_answer !== resp.answer && (
        <details className="rounded-lg border border-edge bg-panel p-4 text-xs">
          <summary className="cursor-pointer text-muted">
            Raw model answer (before audit redaction)
          </summary>
          <pre className="mt-3 whitespace-pre-wrap font-mono text-muted">
            {resp.raw_answer}
          </pre>
        </details>
      )}
    </div>
  );
}

function AuditPanel({ audit }: { audit: ChatAudit }) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
      <AuditBox
        label="cited sources"
        items={audit.cited_sources}
        tone="ok"
        empty="—"
      />
      <AuditBox
        label="uncited numbers (redacted)"
        items={audit.uncited_numbers}
        tone="warn"
        empty="none"
      />
      <AuditBox
        label="invalid citations"
        items={audit.invalid_citations}
        tone="danger"
        empty="none"
      />
    </div>
  );
}

function AuditBox({
  label,
  items,
  tone,
  empty,
}: {
  label: string;
  items: string[];
  tone: "ok" | "warn" | "danger";
  empty: string;
}) {
  const color =
    tone === "ok" ? "text-ok" : tone === "warn" ? "text-warn" : "text-danger";
  return (
    <div className="rounded-lg border border-edge bg-panel p-3">
      <div className="text-xs text-muted">{label}</div>
      {items.length === 0 ? (
        <div className="mt-1 text-sm text-muted">{empty}</div>
      ) : (
        <ul className={`mt-1 space-y-0.5 font-mono text-xs ${color}`}>
          {items.map((it, i) => (
            <li key={`${it}-${i}`} className="truncate" title={it}>
              {it}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TraceList({ trace }: { trace: ToolTraceEntry[] }) {
  if (trace.length === 0) return null;
  return (
    <details className="rounded-lg border border-edge bg-panel p-4 text-xs">
      <summary className="cursor-pointer text-muted">
        Tool trace ({trace.length} call{trace.length === 1 ? "" : "s"})
      </summary>
      <ol className="mt-3 space-y-2 font-mono">
        {trace.map((t, i) => (
          <li
            key={i}
            className="rounded-md border border-edge bg-ink p-2 text-muted"
          >
            <div className="flex items-center justify-between">
              <span className="text-white">
                step {t.step} · {t.tool}
              </span>
              {t.error ? (
                <span className="text-danger">error</span>
              ) : (
                <span>{t.rows_returned} row{t.rows_returned === 1 ? "" : "s"}</span>
              )}
            </div>
            {Object.keys(t.args).length > 0 && (
              <pre className="mt-1 whitespace-pre-wrap text-[11px]">
                {JSON.stringify(t.args, null, 2)}
              </pre>
            )}
            {t.error && (
              <pre className="mt-1 whitespace-pre-wrap text-[11px] text-danger">
                {t.error}
              </pre>
            )}
          </li>
        ))}
      </ol>
    </details>
  );
}

// ---------------------------------------------------------------------------
// Shared bits
// ---------------------------------------------------------------------------

function ErrorBox({ message }: { message: string }) {
  return (
    <div className="mb-6 rounded-md border border-danger/40 bg-danger/10 p-3 font-mono text-xs text-danger">
      {message}
    </div>
  );
}

function EmptyHint({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-md border border-dashed border-edge p-10 text-center text-sm text-muted">
      {children}
    </div>
  );
}
