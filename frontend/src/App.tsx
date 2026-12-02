import { useCallback, useEffect, useRef, useState } from 'react'
import { create } from 'zustand'
import IntentInput from './components/IntentInput'
import ActivityFeed from './components/ActivityFeed'
import StrategyEventsFeed from './components/StrategyEventsFeed'
import CodePanel from './components/CodePanel'
import RunPanel from './components/RunPanel'
import StrategyLogs from './components/StrategyLogs'
import StatusStepper from './components/StatusStepper'
import LoginGate from './components/LoginGate'
import ClearRunsDialog from './components/ClearRunsDialog'
import EnvironmentSwitcher from './components/EnvironmentSwitcher'
import { captureRequestedEnvironment, hasUnsavedCode, switchBlockedReason } from './config/environments'
import { useEnvironmentStore } from './config/environmentStore'
import { eventsUrl, stopUrl } from './lib/runUrls'
import type { MaxLossConfirmation } from './lib/submission'
import type { ActivityEntry, StrategyRawEvent, StudioEvent, WorkflowStep } from './types'
import { toolToStep } from './types'
import { authHeaders, peekIdToken } from './auth/cognito'
import { useSessionStore } from './auth/sessionStore'

// Before login, which redirects and drops ?env=
captureRequestedEnvironment()

// ---------------------------------------------------------------------------
// Global store
// ---------------------------------------------------------------------------

export interface ModelSettings {
  generateModel: string
  validateModel: string
  monitorModel: string
  validationProfile: string
}

const DEFAULT_MODEL_SETTINGS: ModelSettings = {
  generateModel: 'claude-sonnet-5',
  validateModel: 'gpt-4o-mini',
  monitorModel:  'gpt-4o-mini',
  validationProfile: 'prod',
}

interface StudioState {
  isRunning: boolean
  step: WorkflowStep
  activity: ActivityEntry[]
  strategyEvents: StrategyRawEvent[]  // raw supervisor events from SSE gateway
  code: string
  savedCode: string          // last persisted version — used to detect unsaved changes
  loadedStrategyName: string | null   // tracks which file code was loaded from
  // Where the code came from ("file:x", "published:id", "new:1"). Changes when
  // different code is loaded or generated, but not with Fix Code. The submit
  // form uses it to know when it's still the same strategy.
  strategySource: string
  toolsAvailable: string[]
  activeStrategyId: string | null     // set after submit_strategy succeeds
  activeSupervisorId: string | null   // which supervisor that strategy was submitted to
  activeEnvironmentId: string | null  // which environment that strategy was submitted to
  // Submitted and still being watched; its ending hasn't arrived. Stays true
  // after Stop and New Run, which don't close the event stream.
  awaitingEnd: boolean
  modelSettings: ModelSettings
  pendingSubmission: {
    class_name: string
    legs: Array<{ leg_id: string; symbol: string; quantity: number; side: string; tif: string }>
    params: Array<{ name: string; type: 'int' | 'float' | 'bool' | 'str'; value: string | number | boolean }>
    isFirstSubmit: boolean
  } | null

  setRunning: (v: boolean) => void
  setStep: (s: WorkflowStep) => void
  addActivity: (e: ActivityEntry) => void
  updateLastActivity: (id: string, patch: Partial<ActivityEntry>) => void
  addStrategyEvent: (e: StrategyRawEvent) => void
  addStrategyEvents: (batch: StrategyRawEvent[]) => void
  clearStrategyEvents: () => void
  setCode: (c: string) => void
  setSavedCode: (c: string) => void
  setLoadedStrategyName: (name: string | null) => void
  setStrategySource: (source: string) => void
  setTools: (t: string[]) => void
  setActiveStrategyId: (id: string | null) => void
  setActiveSupervisorId: (id: string | null) => void
  setActiveEnvironmentId: (id: string | null) => void
  setAwaitingEnd: (v: boolean) => void
  setModelSettings: (s: ModelSettings) => void
  setPendingSubmission: (v: StudioState['pendingSubmission']) => void
  reset: () => void
}

const MAX_LIVE_EVENTS = 300

export const useStore = create<StudioState>((set) => ({
  isRunning: false,
  step: 'idle',
  activity: [],
  strategyEvents: [],
  code: '',
  savedCode: '',
  loadedStrategyName: null,
  strategySource: 'new:0',
  toolsAvailable: [],
  activeStrategyId: null,
  activeSupervisorId: null,
  activeEnvironmentId: null,
  awaitingEnd: false,
  modelSettings: DEFAULT_MODEL_SETTINGS,
  pendingSubmission: null,

  setRunning: (v) => set({ isRunning: v }),
  setStep: (s) => set({ step: s }),
  addActivity: (e) => set((s) => ({ activity: [...s.activity, e] })),
  updateLastActivity: (id, patch) =>
    set((s) => ({
      activity: s.activity.map((e) => (e.id === id ? { ...e, ...patch } : e)),
    })),
  addStrategyEvent: (e) => set((s) => {
    const next = [...s.strategyEvents, e]
    return { strategyEvents: next.length > MAX_LIVE_EVENTS ? next.slice(-MAX_LIVE_EVENTS) : next }
  }),
  addStrategyEvents: (batch) => set((s) => {
    const next = [...s.strategyEvents, ...batch]
    return { strategyEvents: next.length > MAX_LIVE_EVENTS ? next.slice(-MAX_LIVE_EVENTS) : next }
  }),
  clearStrategyEvents: () => set({ strategyEvents: [] }),
  setCode: (c) => set({ code: c }),
  setSavedCode: (c) => set({ savedCode: c }),
  setLoadedStrategyName: (name) => set({ loadedStrategyName: name }),
  setStrategySource: (source) => set({ strategySource: source }),
  setTools: (t) => set({ toolsAvailable: t }),
  setActiveStrategyId: (id) => set({ activeStrategyId: id }),
  setActiveSupervisorId: (id) => set({ activeSupervisorId: id }),
  setActiveEnvironmentId: (id) => set({ activeEnvironmentId: id }),
  setAwaitingEnd: (v) => set({ awaitingEnd: v }),
  setModelSettings: (s) => set({ modelSettings: s }),
  setPendingSubmission: (v) => set({ pendingSubmission: v }),
  reset: () => set({ isRunning: false, step: 'idle', activity: [], strategyEvents: [], code: '', savedCode: '', loadedStrategyName: null, activeStrategyId: null, activeSupervisorId: null, activeEnvironmentId: null, pendingSubmission: null }),
}))

// ---------------------------------------------------------------------------
// Streaming fetch helper
// ---------------------------------------------------------------------------

let newStrategyCount = 0
/** A source for code that isn't from a file or the registry. */
const newStrategySource = () => `new:${++newStrategyCount}`

let entryId = 0
const nextId = () => String(++entryId)

async function streamResubmit(
  code: string,
  legs: object[],
  strategyParams: Record<string, unknown>,
  environmentId: string,
  supervisorId: string,
  onEvent: (event: StudioEvent) => void,
  signal: AbortSignal,
  monitorModel?: string,
  startTime?: string,
  endTime?: string,
  validationProfile?: string,
  maxLossConfirmation?: MaxLossConfirmation,
) {
  const response = await fetch('/api/resubmit-strategy', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({
      code,
      legs,
      strategy_params: strategyParams,
      environment: environmentId,
      supervisor_id: supervisorId,
      monitor_model: monitorModel,
      ...(startTime ? { start_time: startTime } : {}),
      ...(endTime   ? { end_time:   endTime   } : {}),
      ...(validationProfile ? { validation_profile: validationProfile } : {}),
      ...(maxLossConfirmation ? { max_loss_confirmation: maxLossConfirmation } : {}),
    }),
    signal,
  })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  if (!response.body) throw new Error('No response body')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue
      try { onEvent(JSON.parse(line.slice(6)) as StudioEvent) } catch { /* ignore */ }
    }
  }
}


async function streamWorkflow(
  intent: string,
  environmentId: string,
  onEvent: (event: StudioEvent) => void,
  signal: AbortSignal,
  strategyName?: string,
  existingCode?: string,
  workflowMode?: string,
  modelSettings?: ModelSettings,
) {
  const response = await fetch('/api/run-strategy', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({
      intent,
      environment: environmentId,
      ...(strategyName ? { strategy_name: strategyName } : {}),
      ...(existingCode ? { existing_code: existingCode } : {}),
      ...(workflowMode ? { workflow_mode: workflowMode } : {}),
      ...(modelSettings ? {
        generate_model: modelSettings.generateModel,
        validate_model: modelSettings.validateModel,
        monitor_model:  modelSettings.monitorModel,
        validation_profile: modelSettings.validationProfile,
      } : {}),
    }),
    signal,
  })

  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  if (!response.body) throw new Error('No response body')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue
      try {
        onEvent(JSON.parse(line.slice(6)) as StudioEvent)
      } catch { /* ignore malformed */ }
    }
  }
}

// ---------------------------------------------------------------------------
// App
// ---------------------------------------------------------------------------

let strategyEventId = 0
const nextStrategyEventId = () => String(++strategyEventId)

export default function App() {
  const {
    isRunning, step, code, savedCode, loadedStrategyName, modelSettings,
    activeStrategyId, activeSupervisorId, activeEnvironmentId, awaitingEnd, setActiveEnvironmentId, setAwaitingEnd,
    setRunning, setStep, addActivity, updateLastActivity, addStrategyEvent, clearStrategyEvents,
    setCode, setSavedCode, setLoadedStrategyName, setStrategySource, setTools, setActiveStrategyId, setActiveSupervisorId, setModelSettings, setPendingSubmission, reset,
  } = useStore()
  const abortRef = useRef<AbortController | null>(null)
  const eventSourceRef = useRef<EventSource | null>(null)
  const [rightPanel, setRightPanel] = useState<'code' | 'qa' | 'logs'>('code')
  const [leftPanel, setLeftPanel] = useState<'activity' | 'events'>('activity')

  const liveTextIdRef = useRef<string | null>(null)
  const liveTextTurnRef = useRef<number | null>(null)

  const environments = useEnvironmentStore()
  const loadEnvironments = environments.load
  const loginStatus = useSessionStore((s) => s.status)
  useEffect(() => {
    if (loginStatus === 'authenticated') void loadEnvironments()
  }, [loginStatus, loadEnvironments])

  const openStrategyEventSource = useCallback((strategyId: string, environmentId: string) => {
    // Close any existing connection
    if (eventSourceRef.current) {
      eventSourceRef.current.close()
      eventSourceRef.current = null
    }
    setAwaitingEnd(false)
    clearStrategyEvents()

    // EventSource can't set an Authorization header, so the same Cognito
    // token authHeaders() sends elsewhere goes as a query param instead —
    // the backend requires it (see backend/main.py's api_strategy_events).
    const es = new EventSource(eventsUrl(strategyId, environmentId, peekIdToken()))
    eventSourceRef.current = es

    // RAF batching: buffer incoming events and flush into the store at most once per frame
    const eventBuffer: import('./types').StrategyRawEvent[] = []
    let rafPending = false
    let terminalPending: { step: 'done'; running: false } | null = null

    const flushBuffer = () => {
      rafPending = false
      if (eventBuffer.length > 0) {
        const batch = eventBuffer.splice(0)
        useStore.getState().addStrategyEvents(batch)
      }
      if (terminalPending) {
        setStep(terminalPending.step)
        setRunning(terminalPending.running)
        terminalPending = null
        es.close()
        eventSourceRef.current = null
        setAwaitingEnd(false)
      }
    }

    es.onmessage = (ev) => {
      try {
        const raw = JSON.parse(ev.data) as Record<string, unknown>
        const eventType = (raw.event_type ?? raw.type ?? 'unknown') as string
        if (eventType === 'stream_end' || eventType === 'relay_error') {
          es.close()
          eventSourceRef.current = null
          setAwaitingEnd(false)
          return
        }
        const terminationType = raw.termination_type as 'COMPLETED' | 'EXPIRED' | 'STOPPED' | 'FAILED' | undefined
        eventBuffer.push({
          id: nextStrategyEventId(),
          timestamp: Date.now(),
          eventType,
          strategyId: raw.strategy_id as string | undefined,
          raw,
          terminationType,
        })
        if (terminationType) {
          // Mark terminal — will be acted on in the next flush
          terminalPending = { step: 'done', running: false }
        }
        if (!rafPending) {
          rafPending = true
          requestAnimationFrame(flushBuffer)
        }
      } catch { /* ignore malformed */ }
    }

    // Do NOT call es.close() here — that would cancel the browser's built-in
    // auto-reconnect. Transient drops (network hiccup, server restart) recover
    // automatically. The stream_end / flushBuffer paths still close explicitly
    // when a terminal event or clean shutdown is received.
    es.onerror = () => {
      // CONNECTING means the browser is reconnecting by itself. CLOSED means it
      // gave up, such as after a refused request (wrong environment, no access).
      // That isn't an ending: only a terminal event ends a run.
      if (es.readyState !== EventSource.CLOSED || eventSourceRef.current !== es) return
      eventSourceRef.current = null
      setAwaitingEnd(false)
      setLeftPanel('activity')  // the events panel is showing, so this would be hidden
      addActivity({
        id: nextId(), type: 'error', timestamp: Date.now(),
        content: `Live events for ${strategyId} couldn't be opened, so new events aren't being saved. ` +
          'If the strategy was submitted, it may still be running.',
      })
    }
  }, [clearStrategyEvents, setStep, setRunning, setAwaitingEnd, addActivity])

  // Load a strategy into the editor without running
  const handleLoad = useCallback(async (strategyName: string) => {
    const r = await fetch(`/api/strategies/${strategyName}`, { headers: authHeaders() })
    const d = await r.json()
    setCode(d.code)
    setSavedCode(d.code)
    setLoadedStrategyName(strategyName)
    setStrategySource(`file:${strategyName}`)
  }, [setCode, setSavedCode, setLoadedStrategyName, setStrategySource])

  // Pull a published agent's source into the editor as an unsaved local copy —
  // not linked to a local file, so Save As / Publish name it explicitly.
  const handleOpenPublished = useCallback(async (strategyId: string) => {
    const r = await fetch(`/api/published-strategies/${encodeURIComponent(strategyId)}`, { headers: authHeaders() })
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    const d = await r.json()
    const src: string = d.code ?? ''
    if (!src) throw new Error('no inline source for this agent')
    setCode(src)
    setStrategySource(`published:${strategyId}`)
    setSavedCode('')
    setLoadedStrategyName(null)
    setRightPanel('code')
  }, [setCode, setSavedCode, setLoadedStrategyName])

  const handleRun = useCallback(async (
    intent: string,
    strategyName?: string,
    existingCode?: string,
    workflowMode?: string,
  ) => {
    const environmentId = useEnvironmentStore.getState().active?.id
    if (!environmentId) {
      setLeftPanel('activity')
      addActivity({
        id: nextId(), type: 'error', timestamp: Date.now(),
        content: 'Choose an environment at the top of the page before running.',
      })
      return
    }
    // Fix Code sends existing code with no name, so it's still the same strategy
    if (!existingCode) setStrategySource(newStrategySource())
    else if (strategyName) setStrategySource(`file:${strategyName}`)
    reset()
    liveTextIdRef.current = null
    liveTextTurnRef.current = null
    setRunning(true)
    setStep(existingCode ? 'validating' : 'generating')
    if (existingCode) {
      setCode(existingCode)
      setSavedCode(existingCode)
      setLoadedStrategyName(strategyName ?? null)
    }

    abortRef.current = new AbortController()
    let codeBuffer = existingCode ?? ''

    const handleEvent = (event: StudioEvent) => {
      const ts = Date.now()

      switch (event.type) {
        case 'tools_ready':
          setTools(event.tools)
          addActivity({ id: nextId(), type: 'tools_ready', timestamp: ts, content: `${event.count} MCP tools loaded: ${event.tools.join(', ')}` })
          break

        case 'thinking':
          if (liveTextIdRef.current) {
            updateLastActivity(liveTextIdRef.current, { live: false })
            liveTextIdRef.current = null
          }
          addActivity({ id: nextId(), type: 'thinking', timestamp: ts, turn: event.turn, model: event.model })
          break

        case 'text_delta': {
          if (liveTextIdRef.current && liveTextTurnRef.current === event.turn) {
            updateLastActivity(liveTextIdRef.current, {
              content: (useStore.getState().activity.find(e => e.id === liveTextIdRef.current)?.content ?? '') + event.delta,
            })
          } else {
            if (liveTextIdRef.current) {
              updateLastActivity(liveTextIdRef.current, { live: false })
            }
            const id = nextId()
            liveTextIdRef.current = id
            liveTextTurnRef.current = event.turn
            addActivity({ id, type: 'text_delta', timestamp: ts, content: event.delta, turn: event.turn, live: true, model: event.model })
          }
          break
        }

        case 'tool_call_start':
          if (liveTextIdRef.current) {
            updateLastActivity(liveTextIdRef.current, { live: false })
            liveTextIdRef.current = null
          }
          addActivity({ id: nextId(), type: 'tool_call_start', timestamp: ts, toolName: event.name, turn: event.turn })
          break

        case 'tool_call': {
          const derived = toolToStep(event.name)
          if (derived) setStep(derived)
          const inp = event.input as Record<string, unknown>
          const code = (inp.code ?? (inp.config_json as Record<string, unknown>)?.code ?? '') as string
          if (code && code !== codeBuffer) {
            codeBuffer = code
            setCode(codeBuffer)
          }
          addActivity({ id: nextId(), type: 'tool_call', timestamp: ts, toolName: event.name, toolInput: event.input, turn: event.turn })
          break
        }

        case 'tool_executing':
          addActivity({ id: nextId(), type: 'tool_executing', timestamp: ts, toolName: event.name, turn: event.turn })
          break

        case 'tool_result':
          addActivity({ id: nextId(), type: 'tool_result', timestamp: ts, toolName: event.name, toolContent: event.content, durationMs: event.duration_ms, toolFailed: event.failed, turn: event.turn })
          break

        case 'tool_error':
          addActivity({ id: nextId(), type: 'tool_error', timestamp: ts, toolName: event.name, toolError: event.error, durationMs: event.duration_ms, turn: event.turn })
          break

        case 'rate_limit_retry':
          addActivity({ id: nextId(), type: 'rate_limit_retry', timestamp: ts, content: event.message })
          break

        case 'params_ready':
          // Strategy generated + validated — store the code and hand legs/params to the UI
          setCode(event.code)
          setSavedCode(event.code)
          setPendingSubmission({ class_name: event.class_name, legs: event.legs, params: event.params, isFirstSubmit: true })
          break

        case 'turn_complete':
          if (liveTextIdRef.current) {
            updateLastActivity(liveTextIdRef.current, { live: false })
            liveTextIdRef.current = null
          }
          break

        case 'done': {
          if (liveTextIdRef.current) {
            updateLastActivity(liveTextIdRef.current, { live: false })
            liveTextIdRef.current = null
          }
          // If a strategy was submitted, stay in monitoring state — EventSource drives done
          const hasActiveStrategy = Boolean(useStore.getState().activeStrategyId)
          if (!hasActiveStrategy) {
            setStep('done')
            setRunning(false)
          }
          break
        }

        case 'stream_end':
          if (!useStore.getState().activeStrategyId) {
            setRunning(false)
          }
          break

        case 'error':
          if (liveTextIdRef.current) {
            updateLastActivity(liveTextIdRef.current, { live: false })
            liveTextIdRef.current = null
          }
          setStep('error')
          setRunning(false)
          addActivity({ id: nextId(), type: 'error', timestamp: ts, content: event.message })
          break
      }
    }

    try {
      await streamWorkflow(intent, environmentId, handleEvent, abortRef.current.signal, strategyName, existingCode, workflowMode, modelSettings)
    } catch (err: unknown) {
      if (err instanceof Error && err.name !== 'AbortError') {
        setStep('error')
        addActivity({ id: nextId(), type: 'error', timestamp: Date.now(), content: String(err) })
      }
    } finally {
      // Only stop running if no strategy is being monitored
      if (!useStore.getState().activeStrategyId) {
        setRunning(false)
      }
    }
  }, [reset, setRunning, setStep, setCode, setSavedCode, setLoadedStrategyName, setTools, setActiveStrategyId, openStrategyEventSource, setModelSettings, setPendingSubmission, addActivity, updateLastActivity, modelSettings])

  const handleStop = useCallback(() => {
    abortRef.current?.abort()
    // Do NOT close the EventSource here — the relay must stay alive to receive
    // strategy.stopped from the gateway. The terminal event handler in flushBuffer
    // will close the EventSource once strategy.stopped arrives.
    setRunning(false)
    setStep('done')   // keep 'done' so the post-run panel stays visible
    // The environment this run was submitted to, saved with it
    const { activeStrategyId, activeSupervisorId, activeEnvironmentId } = useStore.getState()
    if (activeStrategyId && activeSupervisorId && activeEnvironmentId) {
      fetch(stopUrl(activeStrategyId, activeEnvironmentId, activeSupervisorId), {
        method: 'POST',
        headers: authHeaders(),
      }).catch((err) => console.error('[stop-strategy] failed:', err))
    } else {
      console.warn('[stop] no active strategy, supervisor or environment — stop_strategy not called')
    }
  }, [setRunning, setStep])

  const handleResubmit = useCallback(async (
    legs: object[],
    strategyParams: Record<string, unknown>,
    currentCode: string,
    supervisorId: string,
    startTime?: string,
    endTime?: string,
    maxLossConfirmation?: MaxLossConfirmation,
  ) => {
    if (!currentCode) {
      console.error('[resubmit] no code — aborting')
      return
    }
    const environmentId = useEnvironmentStore.getState().active?.id
    if (!environmentId) {
      console.error('[resubmit] no environment chosen — aborting')
      return
    }
    // Clear activity feed and refs without wiping code
    liveTextIdRef.current = null
    liveTextTurnRef.current = null
    useStore.setState({ activity: [], activeStrategyId: null, activeSupervisorId: null, activeEnvironmentId: null })
    setRunning(true)
    setStep('submitting')
    setCode(currentCode)

    abortRef.current = new AbortController()

    const handleEvent = (event: StudioEvent) => {
      const ts = Date.now()
      switch (event.type) {
        case 'thinking':
          if (liveTextIdRef.current) { updateLastActivity(liveTextIdRef.current, { live: false }); liveTextIdRef.current = null }
          addActivity({ id: nextId(), type: 'thinking', timestamp: ts, turn: event.turn, model: event.model })
          break
        case 'text_delta': {
          if (liveTextIdRef.current && liveTextTurnRef.current === event.turn) {
            updateLastActivity(liveTextIdRef.current, { content: (useStore.getState().activity.find(e => e.id === liveTextIdRef.current)?.content ?? '') + event.delta })
          } else {
            if (liveTextIdRef.current) updateLastActivity(liveTextIdRef.current, { live: false })
            const id = nextId()
            liveTextIdRef.current = id
            liveTextTurnRef.current = event.turn
            addActivity({ id, type: 'text_delta', timestamp: ts, content: event.delta, turn: event.turn, live: true, model: event.model })
          }
          break
        }
        case 'tool_call': {
          const derived = toolToStep(event.name)
          if (derived) setStep(derived)
          const inp = event.input as Record<string, unknown>
          const code = (inp.code ?? (inp.config_json as Record<string, unknown>)?.code ?? '') as string
          if (code) setCode(code)
          if (event.name === 'submit_strategy' && inp.strategy_id) {
            setStep('monitoring')
            setLeftPanel('events')
            openStrategyEventSource(inp.strategy_id as string, environmentId)
          }
          addActivity({ id: nextId(), type: 'tool_call', timestamp: ts, toolName: event.name, toolInput: event.input, turn: event.turn })
          break
        }
        case 'tool_executing': addActivity({ id: nextId(), type: 'tool_executing', timestamp: ts, toolName: event.name, turn: event.turn }); break
        case 'tool_result':   addActivity({ id: nextId(), type: 'tool_result',    timestamp: ts, toolName: event.name, toolContent: event.content, durationMs: event.duration_ms, toolFailed: event.failed, turn: event.turn }); break
        case 'tool_error':    addActivity({ id: nextId(), type: 'tool_error',     timestamp: ts, toolName: event.name, toolError: event.error,   durationMs: event.duration_ms, turn: event.turn }); break
        case 'strategy_submitted':
          setActiveStrategyId(event.strategy_id)
          setActiveSupervisorId(supervisorId)
          setActiveEnvironmentId(environmentId)
          // Null if the ending already arrived, or the stream was refused
          setAwaitingEnd(eventSourceRef.current !== null)
          // EventSource already opened on tool_call — don't reopen
          break
        case 'turn_complete':
          if (liveTextIdRef.current) { updateLastActivity(liveTextIdRef.current, { live: false }); liveTextIdRef.current = null }
          break
        case 'done':
          if (liveTextIdRef.current) { updateLastActivity(liveTextIdRef.current, { live: false }); liveTextIdRef.current = null }
          // Stay running if monitoring via EventSource
          if (!useStore.getState().activeStrategyId) { setStep('done'); setRunning(false) }
          break
        case 'stream_end':
          if (!useStore.getState().activeStrategyId) setRunning(false)
          break
        case 'error':
          if (liveTextIdRef.current) { updateLastActivity(liveTextIdRef.current, { live: false }); liveTextIdRef.current = null }
          setStep('error'); setRunning(false)
          addActivity({ id: nextId(), type: 'error', timestamp: ts, content: event.message })
          break
      }
    }

    try {
      await streamResubmit(currentCode, legs, strategyParams, environmentId, supervisorId, handleEvent, abortRef.current.signal, undefined, startTime, endTime, modelSettings.validationProfile, maxLossConfirmation)
    } catch (err: unknown) {
      if (err instanceof Error && err.name !== 'AbortError') {
        setStep('error')
        addActivity({ id: nextId(), type: 'error', timestamp: Date.now(), content: String(err) })
      }
    } finally {
      if (!useStore.getState().activeStrategyId) setRunning(false)
    }
  }, [reset, setRunning, setStep, setCode, setActiveStrategyId, setActiveSupervisorId, setActiveEnvironmentId, setAwaitingEnd, openStrategyEventSource, addActivity, updateLastActivity, modelSettings])

  const email = useSessionStore((s) => s.email)
  const logout = useSessionStore((s) => s.logout)
  const [showClearRuns, setShowClearRuns] = useState(false)
  // Only for viewing in Run Q&A; never used by Stop, Logs or live events
  const [pastRunId, setPastRunId] = useState<string | null>(null)
  const [analysisBusy, setAnalysisBusy] = useState(false)

  return (
    <LoginGate>
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh', overflow: 'hidden' }}>
      <header style={{
        display: 'flex', alignItems: 'center', gap: 12,
        padding: '0 16px', height: 44,
        background: 'var(--surface)', borderBottom: '1px solid var(--border)',
        flexShrink: 0,
      }}>
        <img src="/lumitecLargeLogo.jpeg" alt="Lumitec" style={{ height: 28, objectFit: 'contain' }} />
        <span style={{ color: 'var(--text-dim)', fontWeight: 400 }}>Agent Studio</span>
        <EnvironmentSwitcher
          status={environments.status}
          error={environments.error}
          available={environments.available}
          active={environments.active}
          problem={environments.problem}
          blockedReason={switchBlockedReason({ isRunning, awaitingEnd, analysisBusy })}
          unsavedCode={hasUnsavedCode(code, savedCode, loadedStrategyName)}
          onRetry={() => void environments.load()}
          onChoose={environments.choose}
        />
        <div style={{ flex: 1 }} />
        <button
          onClick={() => setShowClearRuns(true)}
          title="Manage run databases"
          style={{ padding: '3px 10px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text)', fontSize: 11, cursor: 'pointer' }}
        >
          🗄 Runs
        </button>
        <StatusStepper step={step} />
        {!isRunning && step !== 'idle' && (
          <button
            onClick={() => { reset(); setStrategySource(newStrategySource()) }}
            style={{ marginLeft: 8, padding: '3px 10px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 4, color: 'var(--text-dim)', fontSize: 11, cursor: 'pointer' }}
          >
            ↺ New Run
          </button>
        )}
        <div style={{
          width: 8, height: 8, borderRadius: '50%',
          background: isRunning ? 'var(--green)' : step === 'error' ? 'var(--red)' : 'var(--text-muted)',
          boxShadow: isRunning ? '0 0 6px var(--green)' : 'none',
        }} />
        {email && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginLeft: 8, borderLeft: '1px solid var(--border)', paddingLeft: 12 }}>
            <span style={{ fontSize: 11, color: 'var(--text-dim)', fontFamily: 'var(--font-mono)' }}>
              {email}
            </span>
            <button
              onClick={logout}
              style={{ padding: '2px 8px', background: 'transparent', border: '1px solid var(--border)', borderRadius: 3, color: 'var(--text-muted)', fontSize: 10, cursor: 'pointer' }}
            >
              ⏏
            </button>
          </div>
        )}
      </header>

      <IntentInput environment={environments.active} onRun={handleRun} onLoad={handleLoad} onOpenPublished={handleOpenPublished} onStop={handleStop} onResubmit={handleResubmit} isRunning={isRunning} editorCode={code} modelSettings={modelSettings} onModelSettingsChange={setModelSettings} />

      <div style={{ display: 'flex', flex: 1, overflow: 'hidden' }}>
        <div style={{ width: '45%', borderRight: '1px solid var(--border)', overflow: 'hidden', display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'flex', alignItems: 'center', borderBottom: '1px solid var(--border)', flexShrink: 0 }}>
            {(['activity', 'events'] as const).map(panel => (
              <button key={panel} onClick={() => setLeftPanel(panel)} style={{
                padding: '8px 14px', fontSize: 11, fontFamily: 'var(--font-mono)', letterSpacing: '0.1em',
                fontWeight: 600, border: 'none', borderBottom: leftPanel === panel ? '2px solid var(--accent)' : '2px solid transparent',
                background: 'transparent', color: leftPanel === panel ? 'var(--accent)' : 'var(--text-dim)',
                cursor: 'pointer',
              }}>
                {panel === 'activity' ? 'AGENT ACTIVITY' : 'STRATEGY EVENTS'}
              </button>
            ))}
          </div>
          {leftPanel === 'activity' ? <ActivityFeed /> : <StrategyEventsFeed />}
        </div>

        <div style={{ flex: 1, overflow: 'hidden', display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'flex', alignItems: 'center', borderBottom: '1px solid var(--border)', flexShrink: 0 }}>
            {(['code', 'qa', 'logs'] as const).map(panel => (
              <button key={panel} onClick={() => setRightPanel(panel)} style={{
                padding: '8px 14px', fontSize: 11, fontFamily: 'var(--font-mono)', letterSpacing: '0.1em',
                fontWeight: 600, border: 'none', borderBottom: rightPanel === panel ? '2px solid var(--accent)' : '2px solid transparent',
                background: 'transparent', color: rightPanel === panel ? 'var(--accent)' : 'var(--text-dim)',
                cursor: 'pointer',
              }}>
                {panel === 'code' ? 'STRATEGY CODE' : panel === 'qa' ? 'RUN Q&A' : 'LOGS'}
              </button>
            ))}
          </div>
          {rightPanel === 'code' ? <CodePanel /> : rightPanel === 'qa' ? (
            <RunPanel
              activeStrategyId={activeStrategyId}
              pastRunId={pastRunId}
              onPastRunChange={setPastRunId}
              modelSettings={modelSettings}
              onBusyChange={setAnalysisBusy}
            />
          ) : (
            <StrategyLogs strategyId={activeStrategyId} environmentId={activeEnvironmentId} supervisorId={activeSupervisorId} />
          )}
        </div>
      </div>
      {showClearRuns && <ClearRunsDialog onClose={() => setShowClearRuns(false)} />}
    </div>
    </LoginGate>
  )
}
