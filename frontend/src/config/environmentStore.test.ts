import { beforeEach, describe, expect, it, vi } from 'vitest'

const session = vi.hoisted(() => ({ status: 'authenticated', token: 't', refreshIfNeeded: vi.fn() }))
vi.mock('../auth/cognito', () => ({ authHeaders: () => ({ Authorization: `Bearer ${session.token}` }) }))
vi.mock('../auth/sessionStore', () => ({ useSessionStore: { getState: () => session } }))

import { useEnvironmentStore as store } from './environmentStore'

const USA = { id: 'usa', label: 'USA', account_id: 'USA_001', trader_id: 'T', supervisor_ids: ['USA-1'] }
const NUAM = { id: 'nuam', label: 'NUAM', account_id: 'NUAM_001', trader_id: 'T', supervisor_ids: ['NUAM-TEST-1'] }
const fetchMock = vi.fn()
const reply = (environments: unknown[], ok = true) => ({ ok, status: ok ? 200 : 503, json: async () => ({ environments }) })

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  session.status = 'authenticated'
  session.token = 't'
  session.refreshIfNeeded.mockReset().mockResolvedValue(undefined)
  store.setState({ status: 'idle', error: null, available: [], active: null, problem: null })
})

describe('environment store', () => {
  it('has nothing active until the list loads', async () => {
    let finish!: (v: unknown) => void
    fetchMock.mockReturnValue(new Promise(r => { finish = r }))
    const loading = store.getState().load()
    expect(store.getState()).toMatchObject({ status: 'loading', active: null })
    void store.getState().load()   // StrictMode runs effects twice
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled())
    expect(fetchMock).toHaveBeenCalledTimes(1)
    finish(reply([USA]))
    await loading
    expect(store.getState().active).toEqual(USA)
    expect(fetchMock).toHaveBeenCalledWith('/api/environments', { headers: { Authorization: 'Bearer t' } })
  })

  it('refreshes an expired login before loading the list', async () => {
    session.token = 'expired'
    session.refreshIfNeeded.mockImplementation(async () => { session.token = 'fresh' })
    fetchMock.mockResolvedValue(reply([USA]))
    await store.getState().load()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe('Bearer fresh')
  })

  it('sends nothing if the login has ended, and can load after the next login', async () => {
    session.refreshIfNeeded.mockImplementationOnce(async () => { session.status = 'anonymous' })
    await store.getState().load()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(store.getState()).toMatchObject({ status: 'idle', active: null })

    session.status = 'authenticated'
    fetchMock.mockResolvedValue(reply([USA]))
    await store.getState().load()
    expect(store.getState().active).toEqual(USA)
  })

  it('reports a failed load, chooses nothing and can retry', async () => {
    fetchMock.mockResolvedValueOnce(reply([], false)).mockResolvedValueOnce(reply([NUAM]))
    await store.getState().load()
    expect(store.getState()).toMatchObject({ status: 'error', error: 'HTTP 503', active: null })
    await store.getState().load()
    expect(store.getState()).toMatchObject({ status: 'ready', active: NUAM })
  })

  it('lets the user make the first choice, but not change it without a reload', async () => {
    fetchMock.mockResolvedValue(reply([USA, NUAM]))
    await store.getState().load()
    expect(store.getState().active).toBeNull()
    store.getState().choose('spain')
    expect(store.getState().active).toBeNull()
    store.getState().choose('nuam')
    expect(store.getState()).toMatchObject({ active: NUAM, problem: null })
    store.getState().choose('usa')
    expect(store.getState().active).toEqual(NUAM)
  })
})
