import { useCallback, useEffect, useState } from 'react'
import { authHeaders } from '../auth/cognito'
import { runSourceLabel } from '../config/environments'
import RunQA from './RunQA'

export interface SavedRun {
  strategy_id: string
  stored_at: string | null
  environment: string | null    // saved with the run; null = not recorded
  supervisor_id: string | null
  event_count: number
}

interface Props {
  activeStrategyId: string | null
  /** Past run being viewed. Kept by App so it survives switching tabs. */
  pastRunId: string | null
  onPastRunChange: (id: string | null) => void
  modelSettings: { generateModel: string }
  /** An AI answer is in progress, so the page mustn't reload. */
  onBusyChange: (busy: boolean) => void
}

export function runLabel(run: SavedRun): string {
  const date = run.stored_at ? new Date(run.stored_at).toLocaleString() : 'date not recorded'
  const source = runSourceLabel(run.environment, run.supervisor_id)
  return `${run.strategy_id} — ${source} — ${date}, ${run.event_count.toLocaleString()} events`
}

/**
 * Run Q&A for the current run or a saved one. Viewing a past run only changes
 * this panel: Stop, Logs and the live event feed always use the current run.
 */
export default function RunPanel({ activeStrategyId, pastRunId, onPastRunChange, modelSettings, onBusyChange: notifyBusy }: Props) {
  const [runs, setRuns] = useState<SavedRun[]>([])
  const [error, setError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const abort = new AbortController()
    fetch('/api/run-databases', { headers: authHeaders(), signal: abort.signal })
      .then(r => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`)
        return r.json()
      })
      .then(data => {
        if (abort.signal.aborted) return
        const list = [...((data.databases ?? []) as SavedRun[])]
        list.sort((a, b) => (b.stored_at ?? '').localeCompare(a.stored_at ?? ''))
        setRuns(list)
        setError(null)
      })
      .catch(err => {
        if (!abort.signal.aborted) setError(`Couldn't load past runs (${err instanceof Error ? err.message : String(err)}).`)
      })
    return () => abort.abort()
  }, [activeStrategyId, reload])

  // RunQA also reports false when it closes, so this can't get stuck
  const onBusyChange = useCallback((value: boolean) => {
    setBusy(value)
    notifyBusy(value)
  }, [notifyBusy])

  const viewingPast = pastRunId !== null && pastRunId !== activeStrategyId
  const shownRunId = viewingPast ? pastRunId : activeStrategyId
  const options = runs.filter(r => r.strategy_id !== activeStrategyId)
  const selectedIsListed = options.some(r => r.strategy_id === pastRunId)
  const locked = busy ? 'Wait for the answer to finish before switching runs' : undefined
  const button = {
    fontSize: 10, padding: '3px 8px', borderRadius: 3, border: '1px solid var(--border)',
    background: 'var(--surface)', color: 'var(--text-dim)', whiteSpace: 'nowrap' as const,
    cursor: busy ? 'default' : 'pointer',
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <div style={{ display: 'flex', gap: 6, padding: '6px 10px', borderBottom: '1px solid var(--border)', flexShrink: 0 }}>
        <select
          aria-label="Open past run"
          value={viewingPast ? pastRunId : ''}
          disabled={busy}
          title={locked}
          onChange={e => onPastRunChange(e.target.value || null)}
          style={{ flex: 1, minWidth: 0, fontSize: 11, color: 'var(--text)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 3 }}
        >
          <option value="">{activeStrategyId ? `Current run: ${activeStrategyId}` : 'Open past run…'}</option>
          {viewingPast && !selectedIsListed && <option value={pastRunId}>{pastRunId}</option>}
          {options.map(r => <option key={r.strategy_id} value={r.strategy_id}>{runLabel(r)}</option>)}
        </select>
        <button onClick={() => setReload(n => n + 1)} style={{ ...button, cursor: 'pointer' }}>Refresh list</button>
      </div>

      {error && (
        <div role="alert" style={{ padding: '4px 12px', fontSize: 11, color: 'var(--yellow)' }}>{error}</div>
      )}

      {viewingPast && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '6px 12px', borderBottom: '1px solid var(--border)', fontSize: 11, color: 'var(--yellow)', flexShrink: 0 }}>
          <span style={{ flex: 1 }}>
            <strong>PAST RUN</strong> — saved data only, not updating live. Stop and Logs don't use this run.
            {activeStrategyId && ` The current run is ${activeStrategyId}.`}
          </span>
          <button onClick={() => onPastRunChange(null)} disabled={busy} title={locked} style={button}>
            {activeStrategyId ? 'Show current run' : 'Close past run'}
          </button>
        </div>
      )}

      <div style={{ flex: 1, minHeight: 0 }}>
        {/* key: each run gets its own chat, so a late answer can't appear under another run */}
        <RunQA
          key={shownRunId ?? 'none'}
          strategyId={shownRunId}
          modelSettings={modelSettings}
          onBusyChange={onBusyChange}
        />
      </div>
    </div>
  )
}
