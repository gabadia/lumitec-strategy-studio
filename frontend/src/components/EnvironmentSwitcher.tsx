import { environmentColor, switchEnvironment, switchWarning, type StudioEnvironment } from '../config/environments'

interface Props {
  status: 'idle' | 'loading' | 'ready' | 'error'
  error: string | null
  available: StudioEnvironment[]
  active: StudioEnvironment | null
  problem: string | null
  /** Why switching is blocked, or null. A first choice is never blocked. */
  blockedReason: string | null
  unsavedCode: boolean
  onRetry: () => void
  onChoose: (id: string) => void
}

/** Header selector for where orders go. Changing it reloads the page. */
export default function EnvironmentSwitcher(props: Props) {
  const { status, error, available, active, problem, blockedReason, unsavedCode, onRetry, onChoose } = props

  if (status === 'error') {
    return (
      <span role="alert" style={{ fontSize: 11, color: 'var(--red)' }}>
        Couldn't load environments ({error}).{' '}
        <button onClick={onRetry} style={{ fontSize: 11, cursor: 'pointer' }}>Retry</button>
      </span>
    )
  }
  if (status !== 'ready') {
    return <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Loading environments…</span>
  }

  const color = active ? environmentColor(active.id) : 'var(--yellow)'
  const locked = active !== null && blockedReason !== null

  return (
    <label
      title={locked ? blockedReason : active ? `Orders go to ${active.label} (${active.account_id})` : undefined}
      style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '2px 8px', fontSize: 11, color, border: `1px solid ${color}`, borderRadius: 4 }}
    >
      {problem ? <span role="alert">{problem}</span> : <span>Env</span>}
      {available.length > 0 && (
        <select
          aria-label="Trading environment"
          value={active?.id ?? ''}
          disabled={locked}
          onChange={e => {
            const next = available.find(env => env.id === e.target.value)
            if (!next || next.id === active?.id) return
            if (!active) {
              onChoose(next.id)
            } else if (window.confirm(switchWarning(active, next, unsavedCode))) {
              switchEnvironment(next.id)
            }
            // If they cancel, React puts the selector back to `active`.
          }}
          style={{ fontSize: 11, color: 'var(--text)', background: 'var(--surface)', border: 'none' }}
        >
          {!active && <option value="" disabled>Choose…</option>}
          {available.map(env => <option key={env.id} value={env.id}>{env.label}</option>)}
        </select>
      )}
    </label>
  )
}
