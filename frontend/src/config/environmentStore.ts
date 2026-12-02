import { create } from 'zustand'
import { authHeaders } from '../auth/cognito'
import { useSessionStore } from '../auth/sessionStore'
import {
  chooseEnvironment, rememberEnvironment, requestedEnvironment, type StudioEnvironment,
} from './environments'

interface EnvironmentState {
  status: 'idle' | 'loading' | 'ready' | 'error'
  error: string | null
  available: StudioEnvironment[]
  /** Fixed once set, until the page reloads. */
  active: StudioEnvironment | null
  problem: string | null
  load: () => Promise<void>
  /** First choice only. Changing an existing one needs a reload (switchEnvironment). */
  choose: (id: string) => void
}

export const useEnvironmentStore = create<EnvironmentState>((set, get) => ({
  status: 'idle',
  error: null,
  available: [],
  active: null,
  problem: null,

  load: async () => {
    const { status } = get()
    if (status === 'loading' || status === 'ready') return
    set({ status: 'loading', error: null })
    try {
      // A saved login can look signed in with an expired token. Refresh it
      // first; if that fails, this sends the user back to the login page.
      await useSessionStore.getState().refreshIfNeeded()
      if (useSessionStore.getState().status !== 'authenticated') {
        set({ status: 'idle' })
        return
      }
      const r = await fetch('/api/environments', { headers: authHeaders() })
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const available = ((await r.json()).environments ?? []) as StudioEnvironment[]
      const choice = chooseEnvironment(available, requestedEnvironment())
      if (choice.active) rememberEnvironment(choice.active.id)
      set({ status: 'ready', available, ...choice })
    } catch (err) {
      set({ status: 'error', error: err instanceof Error ? err.message : String(err) })
    }
  },

  choose: (id) => {
    const { active, available } = get()
    const next = available.find(e => e.id === id)
    if (active || !next) return
    rememberEnvironment(next.id)
    set({ active: next, problem: null })
  },
}))
