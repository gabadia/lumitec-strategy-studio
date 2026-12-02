import { useEffect, useState } from 'react'
import { authHeaders } from '../auth/cognito'
import { environmentColor, runSourceLabel } from '../config/environments'

export interface RunWarning {
  severity: 'warning' | 'notice'
  code: string
  title: string
  detail: string
  event_ids: number[]
}

export interface RunFact {
  section: string
  label: string
  value: string
  note: string
  available: boolean
}

export interface RunFactsData {
  strategy_id: string
  environment: string | null    // saved with the run; null = not recorded
  supervisor_id: string | null
  ended: boolean
  last_event_id: number | null
  warnings: RunWarning[]
  facts: RunFact[]
}

const POLL_MS = 5000

/** Calculated by the backend with fixed rules. No AI model is involved. */
export function RunFactsView({ data, error }: { data: RunFactsData | null; error: string | null }) {
  const sections: string[] = []
  for (const f of data?.facts ?? []) if (!sections.includes(f.section)) sections.push(f.section)
  const mono = { fontFamily: 'var(--font-mono)', letterSpacing: '0.05em' }

  return (
    <div style={{ maxHeight: '50%', flexShrink: 0, overflowY: 'auto', padding: '8px 12px', borderBottom: '1px solid var(--border)', fontSize: 11, lineHeight: 1.5 }}>
      <div style={{ ...mono, fontSize: 10, color: 'var(--text-dim)', marginBottom: 4 }}>
        FACTS &amp; WARNINGS
        <span style={{ color: 'var(--text-muted)' }}>
          {' '}— calculated from saved events, no AI
          {data?.last_event_id != null && ` · through event ${data.last_event_id}`}
          {data && !data.ended && ' · no ending recorded yet'}
        </span>
      </div>

      {data && (
        <div style={{ ...mono, fontSize: 10, color: environmentColor(data.environment), marginBottom: 4 }}>
          RUN ENVIRONMENT: {runSourceLabel(data.environment, data.supervisor_id)}
        </div>
      )}

      {error && (
        <div role="alert" style={{ color: 'var(--yellow)', marginBottom: 4 }}>
          {error}{data ? ' The facts below may be out of date.' : ''}
        </div>
      )}
      {!data && !error && <div style={{ color: 'var(--text-muted)' }}>Loading…</div>}

      {data?.warnings.map((w, i) => {
        const color = w.severity === 'warning' ? 'var(--red)' : 'var(--yellow)'
        return (
          <div key={`${w.code}-${i}`} style={{ borderLeft: `3px solid ${color}`, padding: '2px 8px', marginBottom: 6, overflowWrap: 'anywhere' }}>
            <div style={{ color, fontWeight: 600 }}>
              {w.severity === 'warning' ? '⚠ Warning: ' : 'Notice: '}{w.title}
            </div>
            <div style={{ color: 'var(--text-dim)' }}>
              {w.detail}
              {w.event_ids.length > 0 && (
                <span style={{ color: 'var(--text-muted)' }}> Events: {w.event_ids.join(', ')}</span>
              )}
            </div>
          </div>
        )
      })}
      {data && data.warnings.length === 0 && (
        <div style={{ color: 'var(--text-dim)', marginBottom: 4 }}>
          No warnings from the saved events. This doesn't rule out problems that weren't recorded.
        </div>
      )}

      {data && (
        <details>
          <summary style={{ ...mono, fontSize: 10, color: 'var(--text-dim)', cursor: 'pointer' }}>ALL FACTS</summary>
          {sections.map(section => (
            <div key={section} style={{ marginTop: 6 }}>
              <div style={{ ...mono, fontSize: 10, color: 'var(--text-muted)' }}>{section.toUpperCase()}</div>
              {data.facts.filter(f => f.section === section).map((f, i) => (
                <div key={`${f.label}-${i}`} style={{ display: 'flex', gap: 8 }}>
                  <span style={{ flex: '0 0 40%', color: 'var(--text-dim)' }}>{f.label}</span>
                  <span style={{ flex: 1, color: f.available ? 'var(--text)' : 'var(--text-muted)', overflowWrap: 'anywhere' }}>
                    {f.value}
                    {f.note && <span style={{ color: 'var(--text-muted)' }}> ({f.note})</span>}
                  </span>
                </div>
              ))}
            </div>
          ))}
        </details>
      )}
    </div>
  )
}

/** Loads the facts, then refreshes them until the run's ending is recorded. */
export default function RunFacts({ strategyId }: { strategyId: string | null }) {
  const [data, setData] = useState<RunFactsData | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setData(null)
    setError(null)
    if (!strategyId) return
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined

    const load = async () => {
      let ended = false
      try {
        const r = await fetch(`/api/strategies/${encodeURIComponent(strategyId)}/run-facts`, {
          headers: authHeaders(), signal: abort.signal,
        })
        if (r.status === 404) {
          setError('No saved events for this run yet.')
        } else if (!r.ok) {
          throw new Error(`HTTP ${r.status}`)
        } else {
          const next = await r.json() as RunFactsData
          if (abort.signal.aborted) return
          setData(next)
          setError(null)
          ended = next.ended
        }
      } catch (err) {
        if (abort.signal.aborted) return
        setError(`Couldn't load the facts (${err instanceof Error ? err.message : String(err)}). Retrying…`)
      }
      if (!ended && !abort.signal.aborted) timer = setTimeout(load, POLL_MS)
    }

    load()
    return () => {
      abort.abort()
      if (timer) clearTimeout(timer)
    }
  }, [strategyId])

  if (!strategyId) return null
  // Never show one run's facts under another run's ID
  return <RunFactsView data={data?.strategy_id === strategyId ? data : null} error={error} />
}
