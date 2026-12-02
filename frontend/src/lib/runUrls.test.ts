import { describe, expect, it } from 'vitest'
import { eventsUrl, logsUrl, stopUrl } from './runUrls'

const params = (url: string) => Object.fromEntries(new URL(url, 'http://x').searchParams)

describe('run URLs', () => {
  it('always name the environment, and never contain a server address', () => {
    expect(stopUrl('S-1', 'nuam', 'NUAM-TEST-1')).toBe('/api/strategies/S-1/stop?environment=nuam&supervisor_id=NUAM-TEST-1')
    expect(params(logsUrl('S-1', 'usa', 'USA-1', '15m'))).toEqual({ environment: 'usa', supervisor_id: 'USA-1', since: '15m', n: '200' })
    expect(params(eventsUrl('S-1', 'nuam', 'a+b/c='))).toEqual({ environment: 'nuam', token: 'a+b/c=' })
    expect(params(eventsUrl('S-1', 'usa', null))).toEqual({ environment: 'usa' })
  })
})
