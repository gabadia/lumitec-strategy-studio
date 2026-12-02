// The trading environments this user can use, and which one this page uses.
//
// The list comes from GET /environments. The browser only ever knows IDs, never
// URLs. The choice is fixed until the page reloads (switchEnvironment), so the
// supervisors, run and event stream on screen never mix two environments.

export interface StudioEnvironment {
  id: string
  label: string
  account_id: string
  trader_id: string
  supervisor_ids: string[]
}

const STORAGE_KEY = 'studio:environment'
/** Holds ?env= during login, which redirects and drops the query string. */
const REQUEST_KEY = 'studio:environment:requested'
const QUERY_PARAM = 'env'

const COLORS: Record<string, string> = { usa: '#22d3ee', nuam: '#f59e0b' }
const LABELS: Record<string, string> = { usa: 'USA', nuam: 'NUAM' }

export const environmentColor = (id: string | null | undefined) => COLORS[id ?? ''] ?? 'var(--text-dim)'

/** How a saved run's environment is shown. Never guessed: null means not recorded. */
export function runSourceLabel(environment: string | null | undefined, supervisorId: string | null | undefined): string {
  if (!environment) return 'environment not recorded'
  return `${LABELS[environment] ?? environment}${supervisorId ? ` / ${supervisorId}` : ''}`
}

export interface EnvironmentChoice {
  active: StudioEnvironment | null
  /** Why the user has to choose, if they do. */
  problem: string | null
}

/**
 * Pick the environment, or ask. A requested or saved ID that isn't available
 * is never replaced with another environment.
 */
export function chooseEnvironment(available: StudioEnvironment[], requested: string | null): EnvironmentChoice {
  if (available.length === 0) {
    return { active: null, problem: 'No environments are available for your account.' }
  }
  if (requested) {
    const match = available.find(e => e.id === requested)
    if (match) return { active: match, problem: null }
    return { active: null, problem: `Environment "${requested}" isn't available. Choose one to continue.` }
  }
  if (available.length === 1) return { active: available[0], problem: null }
  return { active: null, problem: 'Choose an environment to continue.' }
}

const normalize = (id: string | null) => id?.trim().toLowerCase() || null

/** Remember ?env= before login can drop it. Call once, when the page loads. */
export function captureRequestedEnvironment(): void {
  try {
    const id = normalize(new URLSearchParams(window.location.search).get(QUERY_PARAM))
    if (id) sessionStorage.setItem(REQUEST_KEY, id)
  } catch { /* storage blocked: the URL is still read below */ }
}

/** ?env= first, then the ID saved in this browser. */
export function requestedEnvironment(): string | null {
  try {
    const id = normalize(new URLSearchParams(window.location.search).get(QUERY_PARAM))
    if (id) return id
  } catch { /* ignore */ }
  try {
    const id = normalize(sessionStorage.getItem(REQUEST_KEY))
    if (id) return id
  } catch { /* ignore */ }
  try { return normalize(localStorage.getItem(STORAGE_KEY)) } catch { return null }
}

/** Save a choice. Returns false if this browser can't save it. */
export function rememberEnvironment(id: string): boolean {
  try { sessionStorage.removeItem(REQUEST_KEY) } catch { /* ignore */ }
  try {
    localStorage.setItem(STORAGE_KEY, id)
    return true
  } catch {
    return false
  }
}

/** Save the choice and reload. Drops ?env= so it can't override the choice,
 *  unless the choice couldn't be saved any other way. */
export function switchEnvironment(id: string): void {
  const saved = rememberEnvironment(id)
  const url = new URL(window.location.href)
  if (saved) url.searchParams.delete(QUERY_PARAM)
  else url.searchParams.set(QUERY_PARAM, id)
  window.location.replace(url.toString())
}

export interface SwitchState {
  isRunning: boolean
  /** Submitted, and its ending hasn't arrived (including just after Stop). */
  awaitingEnd: boolean
  analysisBusy: boolean
}

/** Why switching is blocked right now, or null if it isn't. */
export function switchBlockedReason(s: SwitchState): string | null {
  if (s.isRunning) return 'Wait for the run to finish before switching'
  if (s.awaitingEnd) return 'Waiting for the run to end. Switching now would stop saving its events'
  if (s.analysisBusy) return 'Wait for the AI answer to finish before switching'
  return null
}

/** Unsaved code, including generated code that has never been saved to a file. */
export function hasUnsavedCode(code: string, savedCode: string, loadedName: string | null): boolean {
  return code.trim() !== '' && (loadedName === null || code !== savedCode)
}

export function switchWarning(from: StudioEnvironment, to: StudioEnvironment, unsavedCode: boolean): string {
  return [
    `Switch from ${from.label} to ${to.label}?`,
    'The page will reload, which clears the Run Q&A chat. Saved runs are kept.',
    ...(unsavedCode ? ['You have unsaved code, and it will be lost.'] : []),
    `Strategies already running in ${from.label} keep running. After switching, Studio can't ` +
      'control them or save their new events.',
  ].join('\n\n')
}
