// The AI matching queue (Stage 2D.9) controls on the AI Matching page. Job Discovery no longer shows or starts AI
// matching. Every count comes from the API (actual tasks and assessments).
import { useEffect, useState } from "react";
import { useData } from "../api/context";
import { ErrorBox } from "../components/ui";
import { formatTimestamp } from "../dates";
import { CLASSIFICATION_LABELS } from "../types";
import type { MatchingQueueStatus } from "../types";

const POLL_MS = 5000;

/** Polls the queue while work is waiting or running (and once otherwise); calls onChange when results move. */
export function useMatchingQueue(refreshKey: unknown, onChange?: () => void): { status: MatchingQueueStatus | null; error: string | null; reload: () => void } {
  const data = useData();
  const [status, setStatus] = useState<MatchingQueueStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const active = !!status && status.by_state.queued + status.by_state.running > 0 && !status.paused;
  useEffect(() => {
    let cancelled = false;
    let last = "";
    const load = async () => {
      try {
        const next = await data.getMatchingQueue();
        if (cancelled) return;
        const sig = `${next.by_state.current}/${next.by_state.failed}/${next.by_state.stale}/${next.by_state.running}`;
        if (last && sig !== last) onChange?.();
        last = sig;
        setStatus(next);
        setError(null);
      } catch (e) {
        if (!cancelled) setError((e as Error).message);
      }
    };
    void load();
    const timer = active ? window.setInterval(load, POLL_MS) : undefined;
    return () => { cancelled = true; if (timer) window.clearInterval(timer); };
  }, [data, refreshKey, tick, active]);  // eslint-disable-line react-hooks/exhaustive-deps
  return { status, error, reload: () => setTick((t) => t + 1) };
}

/** AI Matching page: provider, availability, counts, failures, and the queue controls. */
export function QueueManager({ refreshKey, onChange }: { refreshKey: unknown; onChange?: () => void }) {
  const data = useData();
  const { status: s, error, reload } = useMatchingQueue(refreshKey, onChange);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  async function act(fn: () => Promise<unknown>, done: (r: never) => string) {
    setBusy(true);
    setActionError(null);
    setMessage(null);
    try {
      setMessage(done((await fn()) as never));
      reload();
      onChange?.();
    } catch (e) {
      setActionError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (!s) return null;
  const b = s.by_state;
  const available = s.local_problem ? "not available" : s.provider_unavailable_until
    ? `unreachable (${s.provider_error_type ?? "error"}); next try after ${formatTimestamp(s.provider_unavailable_until)}` : "available";
  return (
    <section className="card queue-manager" aria-label="Automatic matching queue">
      <h2>Automatic matching</h2>
      <dl className="facts">
        <dt>Local model</dt><dd>{s.provider && s.model ? `${s.model} (${s.provider})` : "Not configured"} · {available}</dd>
        <dt>Today</dt><dd>{s.runs_today} of {s.max_runs_per_day} assessments in the last 24 hours · {s.concurrency} at a time</dd>
        <dt>Jobs</dt><dd>{s.eligible} eligible · {b.current} current · {b.stale} stale · {b.not_evaluated} not assessed
          · {b.insufficient} with too little description</dd>
        <dt>Queue</dt><dd>{b.queued} queued{s.retry_scheduled > 0 && ` (${s.retry_scheduled} waiting to retry)`} · {b.running} assessing
          {s.paused && <strong> · Paused</strong>}</dd>
        {Object.keys(s.by_result).length > 0 && (
          <><dt>Current results</dt><dd>{Object.entries(s.by_result).map(([k, n]) => `${CLASSIFICATION_LABELS[k as keyof typeof CLASSIFICATION_LABELS] ?? k} ${n}`).join(" · ")}</dd></>
        )}
        {b.failed > 0 && (
          <><dt>Failed</dt><dd>{b.failed} jobs{Object.keys(s.failures).length > 0 && <> · by cause: {Object.entries(s.failures).map(([k, n]) => `${k} ${n}`).join(" · ")}</>}</dd></>
        )}
      </dl>
      {s.local_problem && <p className="warn-text small">{s.local_problem}</p>}
      <div className="actions">
        {s.paused
          ? <button type="button" className="btn btn-small" disabled={busy} onClick={() => act(() => data.resumeMatching(), () => "Resumed.")}>Resume</button>
          : <button type="button" className="btn btn-small" disabled={busy} onClick={() => act(() => data.pauseMatching(), () => "Paused. An assessment already running finishes.")}>Pause</button>}
        <button type="button" className="btn btn-small" disabled={busy || b.queued === 0}
          onClick={() => window.confirm(`Cancel ${b.queued} queued assessments? Finished results are kept.`) &&
            act(() => data.cancelQueuedMatching(), (r: { cancelled: number }) => `${r.cancelled} queued assessments cancelled.`)}>
          Cancel queued</button>
        <button type="button" className="btn btn-small" disabled={busy || b.failed === 0 || !!s.local_problem}
          onClick={() => act(() => data.retryFailedMatching(), (r: { queued: number }) => `${r.queued} failed assessments queued again.`)}>
          Retry failed</button>
      </div>
      {message && <p className="notice small" role="status">{message}</p>}
      {actionError && <p className="error small" role="alert">{actionError}</p>}
      <p className="muted small">Job Discovery doesn't queue assessments. Queued assessments run one at a time in the background with
        your local model, never a cloud model; use Analyze match above to assess a saved job now.</p>
    </section>
  );
}
