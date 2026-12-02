import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  captureRequestedEnvironment, chooseEnvironment, hasUnsavedCode, rememberEnvironment,
  requestedEnvironment, runSourceLabel, switchBlockedReason, switchEnvironment, switchWarning,
  type StudioEnvironment,
} from './environments'

const USA: StudioEnvironment = { id: 'usa', label: 'USA', account_id: 'USA_001', trader_id: 'T', supervisor_ids: ['USA-1', 'SPAIN-1'] }
const NUAM: StudioEnvironment = { id: 'nuam', label: 'NUAM', account_id: 'NUAM_001', trader_id: 'T', supervisor_ids: ['NUAM-TEST-1'] }

class FakeStorage {
  data = new Map<string, string>()
  blocked = false
  private check() { if (this.blocked) throw new Error('blocked') }
  getItem(k: string) { this.check(); return this.data.get(k) ?? null }
  setItem(k: string, v: string) { this.check(); this.data.set(k, v) }
  removeItem(k: string) { this.check(); this.data.delete(k) }
}

let local: FakeStorage
let session: FakeStorage
const replace = vi.fn()
function openPage(search = '') {
  vi.stubGlobal('window', {
    location: { search, href: `http://localhost:5174/${search}`, replace },
  })
}

beforeEach(() => {
  local = new FakeStorage()
  session = new FakeStorage()
  replace.mockReset()
  vi.stubGlobal('localStorage', local)
  vi.stubGlobal('sessionStorage', session)
  openPage()
})
afterEach(() => vi.unstubAllGlobals())

describe('chooseEnvironment', () => {
  it('uses a saved or requested environment that is available', () => {
    expect(chooseEnvironment([USA, NUAM], 'nuam').active).toBe(NUAM)
  })
  it('asks when the saved one is unavailable, even if only one is left', () => {
    for (const available of [[USA], [USA, NUAM]]) {
      const choice = chooseEnvironment(available, 'spain')
      expect(choice.active).toBeNull()
      expect(choice.problem).toContain('"spain"')
    }
    expect(chooseEnvironment([USA], 'nuam').active).toBeNull()
  })
  it('with nothing saved, uses the only one or asks', () => {
    expect(chooseEnvironment([NUAM], null).active).toBe(NUAM)
    const choice = chooseEnvironment([USA, NUAM], null)
    expect(choice.active).toBeNull()
    expect(choice.problem).toBeTruthy()
  })
  it('explains when there are none', () => {
    expect(chooseEnvironment([], 'usa')).toEqual({ active: null, problem: expect.stringContaining('No environments') })
  })
})

describe('saved choice', () => {
  it('?env= beats the saved choice and ignores case', () => {
    rememberEnvironment('usa')
    expect(requestedEnvironment()).toBe('usa')
    openPage('?env=NUAM')
    expect(requestedEnvironment()).toBe('nuam')
  })
  it('keeps ?env= through the login redirect, until a choice is made', () => {
    rememberEnvironment('usa')
    openPage('?env=nuam')
    captureRequestedEnvironment()
    openPage('')
    expect(requestedEnvironment()).toBe('nuam')
    rememberEnvironment('usa')
    expect(requestedEnvironment()).toBe('usa')
  })
  it('uses the documented storage key', () => {
    rememberEnvironment('nuam')
    expect(local.getItem('studio:environment')).toBe('nuam')
  })
  it('works when storage is blocked', () => {
    local.blocked = session.blocked = true
    expect(() => captureRequestedEnvironment()).not.toThrow()
    expect(requestedEnvironment()).toBeNull()
    expect(rememberEnvironment('usa')).toBe(false)
  })
})

describe('switchEnvironment', () => {
  it('saves, drops ?env=, keeps other parameters and reloads', () => {
    openPage('?env=usa&x=1')
    switchEnvironment('nuam')
    expect(local.getItem('studio:environment')).toBe('nuam')
    expect(replace).toHaveBeenCalledWith('http://localhost:5174/?x=1')
  })
  it('uses ?env= if the choice cannot be saved', () => {
    local.blocked = true
    switchEnvironment('nuam')
    expect(replace).toHaveBeenCalledWith('http://localhost:5174/?env=nuam')
  })
})

describe('switching rules', () => {
  const idle = { isRunning: false, awaitingEnd: false, analysisBusy: false }
  it('is allowed only when nothing is in progress', () => {
    expect(switchBlockedReason(idle)).toBeNull()
    expect(switchBlockedReason({ ...idle, isRunning: true })).toBeTruthy()
    expect(switchBlockedReason({ ...idle, analysisBusy: true })).toBeTruthy()
  })
  it('stays blocked after Stop until the ending arrives', () => {
    expect(switchBlockedReason({ ...idle, awaitingEnd: true })).toContain('Waiting for the run to end')
  })
  it('counts generated code with no file name as unsaved', () => {
    expect(hasUnsavedCode('x', 'x', null)).toBe(true)
    expect(hasUnsavedCode('x', 'y', 'file')).toBe(true)
    expect(hasUnsavedCode('x', 'x', 'file')).toBe(false)
    expect(hasUnsavedCode('  ', '', null)).toBe(false)
  })
  it('always warns about the chat, and about unsaved code when there is some', () => {
    expect(switchWarning(USA, NUAM, false)).toContain('Run Q&A chat')
    expect(switchWarning(USA, NUAM, false)).not.toContain('unsaved')
    expect(switchWarning(USA, NUAM, true)).toContain('unsaved code')
  })
})

describe('runSourceLabel', () => {
  it('shows what was saved and never guesses', () => {
    expect(runSourceLabel('nuam', 'NUAM-TEST-1')).toBe('NUAM / NUAM-TEST-1')
    expect(runSourceLabel('usa', null)).toBe('USA')
    expect(runSourceLabel(null, null)).toBe('environment not recorded')
    expect(runSourceLabel(undefined, 'USA-1')).toBe('environment not recorded')
  })
})
