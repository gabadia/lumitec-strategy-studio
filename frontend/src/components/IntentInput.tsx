import { useState, useCallback, useEffect, useRef, KeyboardEvent } from 'react'
import type React from 'react'
import { authHeaders } from '../auth/cognito'
import { environmentColor, type StudioEnvironment } from '../config/environments'
import {
  NO_ENTERED_SYMBOLS, buildConfirmation, confirmationKey, formProblems, initialParams, initialWindow,
  maxLossAmount, paramValues, restoreSymbols, strategyKey, timeZoneLabel,
  type ConfigParam, type LegParam, type MaxLossConfirmation,
} from '../lib/submission'
import MaxLossConfirm from './MaxLossConfirm'
import { useStore } from '../App'
import type { ModelSettings } from '../App'
import { ConfirmDialog, AlertDialog } from './Dialogs'

interface StrategyEntry { name: string; source: 'private' | 'shared' }

const AVAILABLE_MODELS = [
  { value: 'claude-opus-5',            label: 'Claude Opus 5' },
  { value: 'claude-sonnet-5',          label: 'Claude Sonnet 5' },
  { value: 'claude-haiku-4-5-20251001', label: 'Claude Haiku 4.5' },
  { value: 'gpt-4o',                   label: 'GPT-4o' },
  { value: 'gpt-4o-mini',              label: 'GPT-4o-mini' },
]

interface Props {
  /** Where orders go. null until it's loaded and chosen; submitting is blocked until then. */
  environment: StudioEnvironment | null
  onRun: (intent: string, strategyName?: string, existingCode?: string, workflowMode?: string) => void
  onLoad: (strategyName: string) => void
  onOpenPublished: (strategyId: string) => void | Promise<void>
  onStop: () => void
  onResubmit: (legs: object[], strategyParams: Record<string, unknown>, code: string, supervisorId: string, startTime: string, endTime: string, maxLossConfirmation?: MaxLossConfirmation) => void
  isRunning: boolean
  editorCode: string   // current code in the editor — used by CODE mode
  modelSettings: ModelSettings
  onModelSettingsChange: (s: ModelSettings) => void
}

const EXAMPLES = [
  'Build an AAPL momentum strategy that buys on strong upward price slope and exits on reversal. Risk limit $500.',
  'Create a TSLA/MSFT pairs trading strategy using z-score mean reversion with entry at z=2.0 and exit at z=0.5.',
  'Build a bid-ask spread capture strategy for MSFT with max inventory of 500 shares.',
]

type Mode = 'prompt' | 'code' | 'existing'

const MODE_LABELS: Record<Mode, string> = {
  prompt: 'PROMPT',
  code: 'CODE',
  existing: 'EXISTING',
}

function StopButton({ onClick }: { onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      style={{
        padding: '6px 16px',
        background: 'var(--red)',
        color: '#fff',
        border: 'none',
        borderRadius: 4,
        fontWeight: 600,
        fontSize: 12,
        cursor: 'pointer',
        whiteSpace: 'nowrap',
      }}
    >
      Stop
    </button>
  )
}

function ActionButton({ label, onClick, enabled }: { label: string; onClick: () => void; enabled: boolean }) {
  return (
    <button
      onClick={onClick}
      disabled={!enabled}
      style={{
        padding: '6px 16px',
        background: enabled ? 'var(--accent)' : 'var(--surface)',
        color: enabled ? '#fff' : 'var(--text-dim)',
        border: 'none',
        borderRadius: 4,
        fontWeight: 600,
        fontSize: 12,
        cursor: enabled ? 'pointer' : 'not-allowed',
        whiteSpace: 'nowrap',
      }}
    >
      {label}
    </button>
  )
}

interface PublishedAgent {
  strategy_id: string
  display_name?: string
  class_name?: string
  visibility?: string
  source?: string
  user_version?: string
  revision?: number
  execution_mode?: string
  mine?: boolean
  // normalized identity (backend fills these, falling back to the legacy
  // fields above when the registry hasn't populated the canonical ones)
  logic_id?: string
  version?: string
  sha256?: string
  // owner-only visible: hidden from everyone else, reversible by republishing
  unpublished?: boolean
}

type PublishedGroup = 'Unpublished (mine)' | 'My Agents' | 'Public Agents' | 'Platform Agents'

// Mirror the desk's NewStrategyDialog grouping so both pickers read the same,
// with one Studio-only addition: unpublished-but-owned agents get their own
// group instead of blending into "My Agents".
function publishedGroup(r: PublishedAgent): PublishedGroup {
  if (r.mine && r.unpublished) return 'Unpublished (mine)'
  if (r.visibility === 'platform' || r.source === 'platform') return 'Platform Agents'
  if (r.mine && r.visibility !== 'public') return 'My Agents'
  return 'Public Agents'
}

// registry `version` is "{user_version}+{revision:010d}" (e.g. "1.0.0+0000000002") —
// render as "{version} revN", matching the desk's NewStrategyDialog picker
// (formatVersionLabel) so a trader sees the same label in both apps, falling
// back to the legacy field when the registry hasn't populated the canonical one.
function shortVersion(r: PublishedAgent): string {
  const v = r.version ?? r.user_version
  if (!v) return ''
  const [base, build] = v.split('+')
  if (!build) return base
  const rev = parseInt(build, 10)
  return Number.isFinite(rev) ? `${base} rev${rev}` : base
}

// Studio wraps a non-2xx registry reply as { detail: { error } } (error is
// either a plain string or { message, errors: [...] } — same shape publish
// already parses). `overrides` supplies status-specific copy (e.g. purge's
// 409/422) ahead of the generic 403/404/fallback handling.
function describeRegistryError(status: number, data: any, overrides: Record<number, string> = {}): string {
  if (overrides[status]) return overrides[status]
  if (status === 403) return "You don't own this strategy."
  if (status === 404) return 'This strategy no longer exists in the registry.'
  const err = data?.detail?.error ?? data?.detail ?? data
  if (typeof err === 'string') return err
  if (err && typeof err === 'object' && typeof err.message === 'string') return err.message
  return `Request failed (HTTP ${status}).`
}

export default function IntentInput({ environment, onRun, onLoad, onOpenPublished, onStop, onResubmit, isRunning, editorCode, modelSettings, onModelSettingsChange }: Props) {
  const [intent, setIntent] = useState('')
  const [mode, setMode] = useState<Mode>('prompt')
  const [strategies, setStrategies] = useState<StrategyEntry[]>([])
  const [selected, setSelected] = useState<string>('')
  const [published, setPublished] = useState<PublishedAgent[]>([])
  const [pubSelected, setPubSelected] = useState<string>('')
  const [pubBusy, setPubBusy] = useState(false)
  const [pubActionBusy, setPubActionBusy] = useState(false)
  const [pubActionAlert, setPubActionAlert] = useState<{ title: string; message: string } | null>(null)
  const [showPurgeConfirm, setShowPurgeConfirm] = useState(false)
  const [codeName, setCodeName] = useState<string>('')
  const [busy, setBusy] = useState(false)
  const [showModels, setShowModels] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [showFeedback, setShowFeedback] = useState(false)
  const [showChangeSubmission, setShowChangeSubmission] = useState(false)
  const [showFixCode, setShowFixCode] = useState(false)
  const [legs, setLegs] = useState<LegParam[]>([])
  const [params, setParams] = useState<ConfigParam[]>([])
  const [parseBusy, setParseBusy] = useState(false)
  const [startTime, setStartTime] = useState('')
  const [endTime, setEndTime] = useState('')
  const [chosenSupervisor, setSupervisorId] = useState('')
  // Only ever one of this environment's supervisors; the first by default
  const supervisors = environment?.supervisor_ids ?? []
  const supervisorId = supervisors.includes(chosenSupervisor) ? chosenSupervisor : supervisors[0] ?? ''
  const [isFirstSubmit, setIsFirstSubmit] = useState(false)
  const [parseError, setParseError] = useState<string | null>(null)
  // NUAM's max_loss confirmation. It only counts while its key matches the
  // form, and any change clears it, so changing a value back doesn't restore it.
  const [currency, setCurrency] = useState('')
  const [confirmedKey, setConfirmedKey] = useState<string | null>(null)
  const enteredRef = useRef(NO_ENTERED_SYMBOLS)
  const strategySource = useStore((s) => s.strategySource)
  const prevRunningRef = useRef(false)

  const setCode = useStore((s) => s.setCode)
  const pendingSubmission = useStore((s) => s.pendingSubmission)
  const setPendingSubmission = useStore((s) => s.setPendingSubmission)

  // Show post-run panels when a run transitions from running → stopped
  useEffect(() => {
    if (prevRunningRef.current && !isRunning) {
      setShowFeedback(true)
    }
    prevRunningRef.current = isRunning
  }, [isRunning])

  // The only place that fills in the submit form
  const environmentId = environment?.id
  const fillForm = useCallback((parsed: { class_name?: string; legs?: LegParam[]; params?: ConfigParam[] }, first: boolean) => {
    const parsedLegs = parsed.legs ?? []
    const key = strategyKey(environmentId ?? '', strategySource, parsed.class_name ?? '', parsedLegs)
    const restored = restoreSymbols(enteredRef.current, key, parsedLegs)
    enteredRef.current = restored.entered
    const window = initialWindow(environmentId)
    setStartTime(window.start)
    setEndTime(window.end)
    setLegs(restored.legs)
    setParams(initialParams(environmentId, parsed.params ?? []))
    setCurrency('')
    setConfirmedKey(null)
    setParseError(null)
    setIsFirstSubmit(first)
    setShowChangeSubmission(true)
  }, [environmentId, strategySource])

  // When the backend emits params_ready after generation+validation,
  // auto-open the Change Submission form pre-populated — user must explicitly submit
  useEffect(() => {
    if (!pendingSubmission) return
    setShowFixCode(false)
    fillForm(pendingSubmission, pendingSubmission.isFirstSubmit)
    setPendingSubmission(null)
  }, [pendingSubmission, setPendingSubmission, fillForm])

  const openChangeSubmission = useCallback(async () => {
    if (!editorCode.trim() || parseBusy) return
    if (!environmentId) {
      setParseError('Choose an environment at the top of the page first.')
      return
    }
    setParseBusy(true)
    setParseError(null)
    try {
      const r = await fetch('/api/parse-strategy', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ code: editorCode, environment: environmentId }),
      })
      // Never open the form from an error reply: it would have no legs
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const parsed = await r.json()
      setShowFeedback(false)
      setShowFixCode(false)
      fillForm(parsed, false)
    } catch (err) {
      setParseError(`Couldn't read the strategy's settings (${err instanceof Error ? err.message : String(err)}).`)
    } finally { setParseBusy(false) }
  }, [editorCode, parseBusy, environmentId, fillForm])

  const updateSymbol = (index: number, value: string) => {
    const symbol = value.toUpperCase()
    const { key, symbols } = enteredRef.current
    enteredRef.current = { key, symbols: { ...symbols, [legs[index].leg_id]: symbol.trim() } }
    setLegs(prev => prev.map((l, j) => (j === index ? { ...l, symbol } : l)))
  }

  const maxLoss = maxLossAmount(params)
  const currentKey = confirmationKey(legs, maxLoss, currency)
  const confirmed = confirmedKey === currentKey
  useEffect(() => {
    if (confirmedKey !== null && confirmedKey !== currentKey) setConfirmedKey(null)
  }, [confirmedKey, currentKey])

  const problems = formProblems({
    environmentId, supervisorId, legs, params, start: startTime, end: endTime, currency, confirmed,
  })
  const canSubmit = problems.length === 0

  const handleResubmit = () => {
    if (!canSubmit) return
    // Convert datetime-local values (local browser time) to ISO 8601 UTC
    const toISO = (local: string) => local ? new Date(local).toISOString() : ''
    const confirmation = environmentId === 'nuam' && maxLoss !== null
      ? buildConfirmation(legs, maxLoss, currency) : undefined
    setConfirmedKey(null) // each submit needs its own confirmation
    setShowChangeSubmission(false)
    setShowFeedback(false)
    onResubmit(
      legs.map(l => ({ ...l, symbol: l.symbol.trim() })), paramValues(params), editorCode, supervisorId,
      toISO(startTime), toISO(endTime), confirmation,
    )
  }

  useEffect(() => {
    if (mode !== 'existing' || strategies.length > 0) return
    fetch('/api/strategies', { headers: authHeaders() })
      .then((r) => r.json())
      .then((d) => setStrategies(d.strategies ?? []))
      .catch(() => {})
  }, [mode, strategies.length])

  useEffect(() => {
    if (mode !== 'existing' || published.length > 0) return
    fetch('/api/published-strategies', { headers: authHeaders() })
      .then((r) => (r.ok ? r.json() : { strategies: [] }))
      .then((d) => setPublished(d.strategies ?? []))
      .catch(() => {})
  }, [mode, published.length])

  const handleOpenPublished = useCallback(async (strategyId: string) => {
    if (!strategyId || isRunning || pubBusy) return
    setPubBusy(true)
    try {
      await onOpenPublished(strategyId)
      setShowFeedback(true)
    } finally {
      setPubBusy(false)
      // Deliberately leave pubSelected set (not reset to '') — Unpublish /
      // Delete permanently act on whichever entry is currently selected, so
      // clearing it here would hide those actions right after opening a copy.
    }
  }, [isRunning, pubBusy, onOpenPublished])

  const selectedPublished = published.find((p) => p.strategy_id === pubSelected)

  const handleUnpublish = useCallback(async () => {
    if (!selectedPublished || pubActionBusy) return
    setPubActionBusy(true)
    try {
      const r = await fetch(`/api/published-strategies/${encodeURIComponent(selectedPublished.strategy_id)}`, {
        method: 'DELETE',
        headers: authHeaders(),
      })
      const data = await r.json().catch(() => null)
      if (!r.ok) {
        setPubActionAlert({ title: 'Unpublish failed', message: describeRegistryError(r.status, data) })
        return
      }
      const sid = selectedPublished.strategy_id
      setPublished((prev) => prev.map((p) => (p.strategy_id === sid ? { ...p, unpublished: true } : p)))
    } catch {
      setPubActionAlert({ title: 'Unpublish failed', message: 'Could not reach the Studio backend.' })
    } finally {
      setPubActionBusy(false)
    }
  }, [selectedPublished, pubActionBusy])

  const handlePurge = useCallback(async () => {
    if (!selectedPublished || pubActionBusy) return
    setShowPurgeConfirm(false)
    setPubActionBusy(true)
    try {
      const sid = selectedPublished.strategy_id
      const r = await fetch(`/api/published-strategies/${encodeURIComponent(sid)}/purge`, {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ confirm: true }),
      })
      const data = await r.json().catch(() => null)
      if (!r.ok) {
        setPubActionAlert({
          title: 'Delete failed',
          message: describeRegistryError(r.status, data, {
            409: 'This strategy must be unpublished before it can be permanently deleted.',
            422: 'The delete confirmation was missing or invalid — try again.',
          }),
        })
        return
      }
      setPublished((prev) => prev.filter((p) => p.strategy_id !== sid))
      setPubSelected('')
    } catch {
      setPubActionAlert({ title: 'Delete failed', message: 'Could not reach the Studio backend.' })
    } finally {
      setPubActionBusy(false)
    }
  }, [selectedPublished, pubActionBusy])

  const handleLoad = useCallback(async () => {
    if (!selected || isRunning || busy) return
    setBusy(true)
    try {
      onLoad(selected)
      // Loading isn't a "run" (isRunning never flips), so the normal
      // running→stopped effect that reveals the post-load action bar never
      // fires — surface it directly so a loaded strategy can be submitted.
      setShowFeedback(true)
    } finally { setBusy(false) }
  }, [selected, isRunning, busy, onLoad])

  const retryWithFeedback = useCallback(() => {
    if (!feedback.trim() || isRunning || busy) return
    // Pass the current editor code as existingCode so Phase 1 reviews and fixes
    // the specific issue rather than regenerating from scratch.
    const fixIntent =
      (intent.trim() ? intent.trim() + '\n\n' : '') +
      `Runtime error to fix:\n${feedback.trim()}`
    setFeedback('')
    setShowFeedback(false)
    setShowFixCode(false)
    onRun(fixIntent, undefined, editorCode, 'fast')
  }, [feedback, intent, editorCode, isRunning, busy, onRun])

  const runWithMode = useCallback(async (workflowMode: string) => {
    if (isRunning || busy) return
    setShowFeedback(false)
    setFeedback('')

    if (mode === 'existing') {
      if (!selected) return
      setBusy(true)
      try {
        const r = await fetch(`/api/strategies/${selected}`, { headers: authHeaders() })
        const d = await r.json()
        onRun(intent.trim(), selected, d.code, workflowMode)
      } finally { setBusy(false) }

    } else if (mode === 'code') {
      if (!editorCode.trim()) return
      onRun(intent.trim(), codeName.trim() || undefined, editorCode, workflowMode)

    } else {
      // prompt
      if (!intent.trim()) return
      onRun(intent.trim(), undefined, undefined, workflowMode)
    }
  }, [intent, editorCode, isRunning, busy, mode, selected, onRun])

  const onKeyDown = useCallback((e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault()
      runWithMode('fast')
    }
  }, [runWithMode])

  const hasContent = mode === 'existing'
    ? !!selected
    : mode === 'code'
    ? !!editorCode.trim()
    : !!intent.trim()

  const canAct = hasContent && !isRunning && !busy

  return (
    <div style={{
      padding: '12px 16px',
      background: 'var(--surface)',
      borderBottom: '1px solid var(--border)',
      flexShrink: 0,
    }}>
      {/* Mode toggle + model settings toggle */}
      <div style={{ display: 'flex', gap: 4, marginBottom: 8, alignItems: 'center' }}>
        {(['prompt', 'code', 'existing'] as Mode[]).map((m) => (
          <button
            key={m}
            onClick={() => !isRunning && setMode(m)}
            style={{
              padding: '3px 12px',
              borderRadius: 4,
              fontSize: 11,
              fontFamily: 'var(--font-mono)',
              fontWeight: 600,
              letterSpacing: '0.05em',
              background: mode === m ? 'var(--accent-dim)' : 'transparent',
              color: mode === m ? 'var(--accent)' : 'var(--text-dim)',
              border: `1px solid ${mode === m ? 'var(--accent)' : 'var(--border)'}`,
              cursor: isRunning ? 'default' : 'pointer',
            }}
          >
            {MODE_LABELS[m]}
          </button>
        ))}
        <div style={{ flex: 1 }} />
        <button
          onClick={() => setShowModels((v) => !v)}
          title="Model settings"
          style={{
            padding: '3px 10px',
            borderRadius: 4,
            fontSize: 11,
            fontFamily: 'var(--font-mono)',
            fontWeight: 600,
            background: showModels ? 'var(--accent-dim)' : 'transparent',
            color: showModels ? 'var(--accent)' : 'var(--text-dim)',
            border: `1px solid ${showModels ? 'var(--accent)' : 'var(--border)'}`,
            cursor: 'pointer',
          }}
        >
          ⚙ Models
        </button>
      </div>

      {/* Model settings row */}
      {showModels && (
        <div style={{
          display: 'flex', gap: 16, alignItems: 'center',
          marginBottom: 8, padding: '6px 10px',
          background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 6,
          flexWrap: 'wrap',
        }}>
          {([
            { key: 'generateModel', label: 'Generate' },
            { key: 'validateModel', label: 'Validate' },
            { key: 'monitorModel',  label: 'Monitor'  },
          ] as { key: keyof ModelSettings; label: string }[]).map(({ key, label }) => (
            <label key={key} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--text-dim)' }}>
              <span style={{ fontFamily: 'var(--font-mono)', letterSpacing: '0.05em' }}>{label}</span>
              <select
                value={modelSettings[key]}
                onChange={(e) => onModelSettingsChange({ ...modelSettings, [key]: e.target.value })}
                disabled={isRunning}
                style={{
                  background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4,
                  color: 'var(--text)', padding: '2px 6px', fontSize: 11,
                  fontFamily: 'var(--font-mono)', cursor: 'pointer',
                }}
              >
                {AVAILABLE_MODELS.map((m) => (
                  <option key={m.value} value={m.value}>{m.label}</option>
                ))}
              </select>
            </label>
          ))}

          {/* Validation profile selector */}
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--text-dim)', marginLeft: 8, paddingLeft: 8, borderLeft: '1px solid var(--border)' }}>
            <span style={{ fontFamily: 'var(--font-mono)', letterSpacing: '0.05em' }}>Profile</span>
            <select
              value={modelSettings.validationProfile}
              onChange={(e) => onModelSettingsChange({ ...modelSettings, validationProfile: e.target.value })}
              disabled={isRunning}
              style={{
                background: modelSettings.validationProfile !== 'prod' ? 'var(--surface-3, #2a2a1a)' : 'var(--surface)',
                border: `1px solid ${modelSettings.validationProfile !== 'prod' ? 'var(--warn, #b8860b)' : 'var(--border)'}`,
                borderRadius: 4,
                color: modelSettings.validationProfile !== 'prod' ? 'var(--warn, #d4a017)' : 'var(--text)',
                padding: '2px 6px', fontSize: 11,
                fontFamily: 'var(--font-mono)', cursor: 'pointer',
              }}
            >
              <option value="prod">prod</option>
              <option value="dev">dev</option>
              <option value="research">research</option>
            </select>
          </label>
        </div>
      )}

      <div style={{
        display: 'flex',
        gap: 8,
        background: 'var(--surface-2)',
        border: '1px solid var(--border)',
        borderRadius: 6,
        padding: '8px 10px',
      }}>
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 6 }}>

          {/* EXISTING: Sandbox + Published Agents selectors, side by side */}
          {mode === 'existing' && (() => {
            const selStyle: React.CSSProperties = {
              maxWidth: '100%',
              background: 'var(--surface)',
              border: '1px solid var(--border)',
              borderRadius: 4,
              padding: '5px 8px',
              fontSize: 12,
              fontFamily: 'var(--font-mono)',
              cursor: 'pointer',
            }
            const caption: React.CSSProperties = {
              fontSize: 10, letterSpacing: '0.1em', color: 'var(--text-dim)', fontFamily: 'var(--font-mono)',
            }
            const hasShared = published.some((p) => p.visibility === 'shared')
            return (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div style={{ display: 'flex', gap: 12, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                    <span style={caption}>SANDBOX</span>
                    <select
                      value={selected}
                      onChange={(e) => setSelected(e.target.value)}
                      disabled={isRunning}
                      style={{ ...selStyle, color: selected ? 'var(--text)' : 'var(--text-dim)' }}
                    >
                      <option value="">— local strategy —</option>
                      {strategies.map((s) => (
                        <option key={s.name} value={s.name}>
                          {s.name}{s.source === 'shared' ? ' (shared)' : ''}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                    <span style={caption}>PUBLISHED AGENTS</span>
                    <select
                      value={pubSelected}
                      onChange={(e) => { setPubSelected(e.target.value); if (e.target.value) handleOpenPublished(e.target.value) }}
                      disabled={isRunning || pubBusy}
                      style={{ ...selStyle, color: pubSelected ? 'var(--text)' : 'var(--text-dim)' }}
                    >
                      <option value="">{pubBusy ? 'Opening…' : '— open a copy —'}</option>
                      {(['Unpublished (mine)', 'My Agents', 'Public Agents', 'Platform Agents'] as const).map((label) => {
                        const list = published.filter(
                          (p) => publishedGroup(p) === label && p.execution_mode !== 'package_path',
                        )
                        return list.length === 0 ? null : (
                          <optgroup key={label} label={label}>
                            {list.map((p) => (
                              <option key={p.strategy_id} value={p.strategy_id} title={p.sha256 ? `sha256: ${p.sha256}` : undefined}>
                                {(p.display_name ?? p.strategy_id)}
                                {p.unpublished ? ' (unpublished)' : ''}
                                {p.visibility === 'shared' ? ' *' : ''}
                                {shortVersion(p) ? `  ·  v${shortVersion(p)}` : ''}
                              </option>
                            ))}
                          </optgroup>
                        )
                      })}
                    </select>
                  </div>

                  {selectedPublished?.mine && (
                    selectedPublished.unpublished ? (
                      <button
                        onClick={() => setShowPurgeConfirm(true)}
                        disabled={pubActionBusy}
                        title="Permanently erase this strategy — cannot be undone"
                        style={{
                          padding: '5px 10px', borderRadius: 4, fontSize: 11, fontFamily: 'var(--font-mono)', fontWeight: 600,
                          background: 'var(--surface-2)', border: '1px solid var(--red)',
                          color: pubActionBusy ? 'var(--text-muted)' : 'var(--red)',
                          cursor: pubActionBusy ? 'default' : 'pointer',
                        }}
                      >
                        Delete permanently…
                      </button>
                    ) : (
                      <button
                        onClick={handleUnpublish}
                        disabled={pubActionBusy}
                        title="Hide this strategy from everyone but you — reversible by publishing it again"
                        style={{
                          padding: '5px 10px', borderRadius: 4, fontSize: 11, fontFamily: 'var(--font-mono)', fontWeight: 600,
                          background: 'var(--surface-2)', border: '1px solid var(--border)',
                          color: pubActionBusy ? 'var(--text-muted)' : 'var(--text-dim)',
                          cursor: pubActionBusy ? 'default' : 'pointer',
                        }}
                      >
                        {pubActionBusy ? 'Unpublishing…' : 'Unpublish'}
                      </button>
                    )
                  )}

                  {isRunning ? (
                    <StopButton onClick={onStop} />
                  ) : (
                    <>
                      <ActionButton label={busy ? 'Loading…' : 'Load'}  onClick={handleLoad}                enabled={!!selected && !busy} />
                      <ActionButton label="Fast Run"                     onClick={() => runWithMode('fast')} enabled={canAct} />
                      <ActionButton label="Full Run"                     onClick={() => runWithMode('full')} enabled={canAct} />
                    </>
                  )}
                </div>
                {hasShared && (
                  <span style={{ ...caption, letterSpacing: 0 }}>* shared within your organization</span>
                )}
                {showPurgeConfirm && selectedPublished && (
                  <ConfirmDialog
                    message={`Permanently delete "${selectedPublished.display_name ?? selectedPublished.strategy_id}"? This erases every version and cannot be undone.`}
                    onYes={handlePurge}
                    onNo={() => setShowPurgeConfirm(false)}
                  />
                )}
                {pubActionAlert && (
                  <AlertDialog
                    title={pubActionAlert.title}
                    message={pubActionAlert.message}
                    onOk={() => setPubActionAlert(null)}
                  />
                )}
              </div>
            )
          })()}

          {/* CODE: filename input + buttons */}
          {mode === 'code' && (
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input
                type="text"
                value={codeName}
                onChange={(e) => setCodeName(e.target.value)}
                disabled={isRunning}
                placeholder="Strategy name (optional)"
                style={{
                  background: 'var(--surface)',
                  border: '1px solid var(--border)',
                  borderRadius: 4,
                  color: 'var(--text)',
                  padding: '5px 8px',
                  fontSize: 12,
                  fontFamily: 'var(--font-mono)',
                  width: 220,
                }}
              />
              {isRunning ? (
                <StopButton onClick={onStop} />
              ) : (
                <>
                  <ActionButton label="Fast Run" onClick={() => runWithMode('fast')} enabled={canAct} />
                  <ActionButton label="Full Run" onClick={() => runWithMode('full')} enabled={canAct} />
                </>
              )}
            </div>
          )}

          {/* Code paste area — CODE mode only, when editor is empty */}
          {mode === 'code' && !editorCode.trim() && (
            <textarea
              placeholder="Paste your Python strategy code here…"
              onChange={(e) => { if (e.target.value) setCode(e.target.value) }}
              disabled={isRunning}
              rows={4}
              style={{
                flex: 1,
                color: isRunning ? 'var(--text-dim)' : 'var(--text)',
                lineHeight: 1.6,
                fontFamily: 'var(--font-mono)',
                fontSize: 11,
              }}
            />
          )}

          {/* Intent textarea — prompt mode always, existing/code modes for notes */}
          {(mode === 'prompt' || mode === 'existing' || (mode === 'code' && !!editorCode.trim())) && (
            <textarea
              value={intent}
              onChange={(e) => setIntent(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder={
                mode === 'prompt'
                  ? 'Describe your trading strategy… (⌘↵ to run)'
                  : 'Optional: notes or adjustments for this run…'
              }
              rows={mode === 'prompt' ? 2 : 1}
              disabled={isRunning}
              style={{
                flex: 1,
                color: isRunning ? 'var(--text-dim)' : 'var(--text)',
                lineHeight: 1.6,
              }}
            />
          )}
        </div>

        {/* Action buttons — PROMPT mode only */}
        {mode === 'prompt' && (
          <div style={{ display: 'flex', flexDirection: 'column', justifyContent: 'center', gap: 6 }}>
            {isRunning ? (
              <StopButton onClick={onStop} />
            ) : (
              <>
                <ActionButton label="Fast ⌘↵" onClick={() => runWithMode('fast')} enabled={canAct} />
                <ActionButton label="Full Run" onClick={() => runWithMode('full')} enabled={canAct} />
              </>
            )}
          </div>
        )}
      </div>

      {/* Post-run action bar — shown after any run stops */}
      {showFeedback && !isRunning && !showChangeSubmission && (
        <div style={{
          marginTop: 8, padding: '8px 10px',
          background: 'var(--surface-2)', border: '1px solid var(--accent)',
          borderRadius: 6, display: 'flex', flexDirection: 'column', gap: 6,
        }}>
          <div style={{ fontSize: 11, color: 'var(--accent)', fontFamily: 'var(--font-mono)', letterSpacing: '0.05em' }}>
            WHAT WOULD YOU LIKE TO DO?
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button
              onClick={openChangeSubmission}
              disabled={!editorCode.trim() || parseBusy}
              style={{ padding: '5px 14px', borderRadius: 4, fontWeight: 600, fontSize: 12, border: '1px solid var(--accent)', background: 'transparent', color: 'var(--accent)', cursor: editorCode.trim() ? 'pointer' : 'not-allowed' }}
            >
              {parseBusy ? 'Loading…' : 'Change Submission'}
            </button>
            <button
              onClick={() => { setShowFeedback(false); setShowFixCode(true) }}
              style={{ padding: '5px 14px', borderRadius: 4, fontWeight: 600, fontSize: 12, border: '1px solid var(--border)', background: 'transparent', color: 'var(--text-dim)', cursor: 'pointer' }}
            >
              Fix Code
            </button>
            <button
              onClick={() => { setShowFeedback(false); setFeedback('') }}
              style={{ padding: '5px 14px', borderRadius: 4, fontWeight: 600, fontSize: 12, border: '1px solid var(--border)', background: 'transparent', color: 'var(--text-muted)', cursor: 'pointer' }}
            >
              Dismiss
            </button>
          </div>
          {/* Fix Code feedback textarea — shown when Fix Code is active */}
          {!showChangeSubmission && !showFeedback && null}
        </div>
      )}

      {/* Fix Code panel */}
      {showFixCode && !isRunning && (
        <div style={{ marginTop: 8, padding: '8px 10px', background: 'var(--surface-2)', border: '1px solid var(--accent)', borderRadius: 6, display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ fontSize: 11, color: 'var(--accent)', fontFamily: 'var(--font-mono)', letterSpacing: '0.05em' }}>
            FIX CODE — describe the issue and the model will regenerate
          </div>
          <textarea
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
            placeholder="e.g. both legs use the same symbol so warmup never completes…"
            rows={2}
            style={{ color: 'var(--text)', lineHeight: 1.6, background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, padding: '6px 8px', fontSize: 12, resize: 'vertical' }}
          />
          <div style={{ display: 'flex', gap: 6 }}>
            <button onClick={retryWithFeedback} disabled={!feedback.trim()}
              style={{ padding: '5px 14px', borderRadius: 4, fontWeight: 600, fontSize: 12, border: 'none', cursor: feedback.trim() ? 'pointer' : 'not-allowed', background: feedback.trim() ? 'var(--accent)' : 'var(--surface)', color: feedback.trim() ? '#fff' : 'var(--text-dim)' }}>
              Fix &amp; Retry
            </button>
            <button onClick={() => { setShowFixCode(false); setShowFeedback(true); setFeedback('') }}
              style={{ padding: '5px 14px', borderRadius: 4, fontWeight: 600, fontSize: 12, border: '1px solid var(--border)', background: 'transparent', color: 'var(--text-dim)', cursor: 'pointer' }}>
              Back
            </button>
          </div>
        </div>
      )}

      {parseError && !showChangeSubmission && (
        <div role="alert" style={{ marginTop: 6, fontSize: 11, color: 'var(--red)' }}>{parseError}</div>
      )}

      {/* Change Submission panel */}
      {showChangeSubmission && !isRunning && (
        <div style={{
          marginTop: 8, padding: '10px 12px',
          background: 'var(--surface-2)', border: '1px solid var(--accent)',
          borderRadius: 6, display: 'flex', flexDirection: 'column', gap: 10,
          maxHeight: '62vh', overflowY: 'auto',
        }}>
          <div style={{ fontSize: 11, color: 'var(--accent)', fontFamily: 'var(--font-mono)', letterSpacing: '0.05em' }}>
            CHANGE SUBMISSION
          </div>

          {/* Legs */}
          {legs.length > 0 && (
            <div>
              <div style={{ fontSize: 11, color: 'var(--text-dim)', marginBottom: 4, fontFamily: 'var(--font-mono)' }}>LEGS</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {legs.map((leg, i) => (
                  <div key={leg.leg_id} style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 11, color: 'var(--text-muted)', fontFamily: 'var(--font-mono)', minWidth: 24 }}>{leg.leg_id}</span>
                    <input value={leg.symbol} onChange={e => updateSymbol(i, e.target.value)}
                      placeholder="Symbol" required aria-invalid={!leg.symbol.trim()} aria-label={`Symbol for leg ${leg.leg_id}`} style={{ width: 130, padding: '3px 6px', fontSize: 12, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: `1px solid ${leg.symbol.trim() ? 'var(--border)' : 'var(--red)'}`, borderRadius: 4, color: 'var(--text)' }} />
                    <input type="number" value={leg.quantity} onChange={e => setLegs(prev => prev.map((l, j) => j === i ? { ...l, quantity: parseInt(e.target.value) || 0 } : l))}
                      style={{ width: 72, padding: '3px 6px', fontSize: 12, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)' }} />
                    <select value={leg.side} onChange={e => setLegs(prev => prev.map((l, j) => j === i ? { ...l, side: e.target.value } : l))}
                      style={{ padding: '3px 6px', fontSize: 12, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)', cursor: 'pointer' }}>
                      <option>BUY</option><option>SELL</option>
                    </select>
                    <select value={leg.tif} onChange={e => setLegs(prev => prev.map((l, j) => j === i ? { ...l, tif: e.target.value } : l))}
                      style={{ padding: '3px 6px', fontSize: 12, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)', cursor: 'pointer' }}>
                      <option>DAY</option><option>GTC</option>
                    </select>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Strategy params */}
          {params.length > 0 && (
            <div>
              <div style={{ fontSize: 11, color: 'var(--text-dim)', marginBottom: 4, fontFamily: 'var(--font-mono)' }}>STRATEGY PARAMS</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {params.map((p, i) => (
                  <div key={p.name} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <span style={{ fontSize: 11, color: 'var(--text-dim)', fontFamily: 'var(--font-mono)', minWidth: 160 }}>{p.name}</span>
                    {p.type === 'bool' ? (
                      <input type="checkbox" checked={!!p.value} onChange={e => setParams(prev => prev.map((q, j) => j === i ? { ...q, value: e.target.checked } : q))} />
                    ) : (
                      <input
                        type={p.type === 'int' || p.type === 'float' ? 'number' : 'text'}
                        step={p.type === 'float' ? '0.01' : '1'}
                        value={p.value as string | number}
                        onChange={e => {
                          const raw = e.target.value
                          const val = raw === '' ? '' : p.type === 'int' ? parseInt(raw) : p.type === 'float' ? parseFloat(raw) : raw
                          setParams(prev => prev.map((q, j) => j === i ? { ...q, value: val } : q))
                        }}
                        style={{ width: 120, padding: '3px 6px', fontSize: 12, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)' }}
                      />
                    )}
                    <span style={{ fontSize: 10, color: 'var(--text-muted)' }}>
                      {p.type}{p.name === 'max_loss' ? " · in the instrument's currency" : ''}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {environmentId === 'nuam' && params.some(p => p.name === 'max_loss') && (
            <MaxLossConfirm
              amount={maxLoss}
              currency={currency}
              symbols={legs.map(l => l.symbol.trim())}
              confirmed={confirmed}
              onCurrencyChange={setCurrency}
              onConfirmChange={on => setConfirmedKey(on ? currentKey : null)}
            />
          )}

          {/* Supervisor */}
          <div>
            <div style={{ fontSize: 11, color: 'var(--text-dim)', marginBottom: 4, fontFamily: 'var(--font-mono)' }}>
              SUPERVISOR
            </div>
            <select value={supervisorId} onChange={e => setSupervisorId(e.target.value)}
              style={{ padding: '3px 6px', fontSize: 12, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)', cursor: 'pointer' }}>
              {supervisors.map(s => <option key={s} value={s}>{s}</option>)}
            </select>
          </div>

          {/* Session timing */}
          <div>
            <div style={{ fontSize: 11, color: 'var(--text-dim)', marginBottom: 4, fontFamily: 'var(--font-mono)' }}>
              SESSION WINDOW
              <span style={{ marginLeft: 6, color: 'var(--text-muted)', fontWeight: 400 }}>
                (your browser's time zone: {timeZoneLabel()})
              </span>
            </div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <label style={{ fontSize: 11, color: 'var(--text-dim)', display: 'flex', alignItems: 'center', gap: 6 }}>
                Start
                <input type="datetime-local" value={startTime} onChange={e => setStartTime(e.target.value)}
                  style={{ padding: '3px 6px', fontSize: 11, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)' }} />
              </label>
              <label style={{ fontSize: 11, color: 'var(--text-dim)', display: 'flex', alignItems: 'center', gap: 6 }}>
                End
                <input type="datetime-local" value={endTime} onChange={e => setEndTime(e.target.value)}
                  style={{ padding: '3px 6px', fontSize: 11, fontFamily: 'var(--font-mono)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)' }} />
              </label>
            </div>
          </div>

          {problems.length > 0 && (
            <div role="alert" style={{ fontSize: 11, color: 'var(--red)' }}>
              {problems.map(problem => <div key={problem}>{problem}</div>)}
            </div>
          )}
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
            <button onClick={handleResubmit} disabled={!canSubmit}
              style={{ padding: '5px 14px', borderRadius: 4, fontWeight: 600, fontSize: 12, border: 'none', background: 'var(--accent)', color: '#fff', cursor: canSubmit ? 'pointer' : 'not-allowed', opacity: canSubmit ? 1 : 0.5 }}>
              {isFirstSubmit ? 'Submit' : 'Resubmit'}
            </button>
            <button onClick={() => { setShowChangeSubmission(false); setShowFeedback(true) }}
              style={{ padding: '5px 14px', borderRadius: 4, fontWeight: 600, fontSize: 12, border: '1px solid var(--border)', background: 'transparent', color: 'var(--text-dim)', cursor: 'pointer' }}>
              Back
            </button>
            {environment && (
              <span style={{ fontSize: 11, fontFamily: 'var(--font-mono)', color: environmentColor(environment.id) }}>
                {environment.label} · {environment.account_id} · {supervisorId}
              </span>
            )}
          </div>
        </div>
      )}

      {/* Example prompts (prompt mode only) */}
      {mode === 'prompt' && !isRunning && !intent && environmentId !== 'nuam' && (
        <div style={{ marginTop: 6, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {EXAMPLES.map((ex, i) => (
            <button
              key={i}
              onClick={() => setIntent(ex)}
              style={{
                padding: '2px 8px',
                background: 'var(--surface-2)',
                border: '1px solid var(--border)',
                borderRadius: 12,
                color: 'var(--text-dim)',
                fontSize: 11,
                cursor: 'pointer',
              }}
            >
              {ex.slice(0, 48)}…
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
