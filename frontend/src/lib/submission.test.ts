import { describe, expect, it } from 'vitest'
import {
  NO_ENTERED_SYMBOLS, buildConfirmation, confirmationKey, formProblems, initialParams, initialWindow,
  maxLossAmount, paramValues, restoreSymbols, strategyKey, timeZoneLabel,
  type ConfigParam, type FormState, type LegParam,
} from './submission'

const leg = (leg_id: string, symbol = ''): LegParam => ({ leg_id, symbol, quantity: 1, side: 'BUY', tif: 'DAY' })
const maxLoss = (value: ConfigParam['value']): ConfigParam => ({ name: 'max_loss', type: 'float', value })
const form = (changes: Partial<FormState> = {}): FormState => ({
  environmentId: 'nuam', supervisorId: 'NUAM-TEST-1', legs: [leg('A', 'CALICHERAA'), leg('B', 'AGUAS-A')],
  params: [maxLoss(500000)], start: '2026-12-01T09:30', end: '2026-12-01T16:00',
  currency: 'CLP', confirmed: true, ...changes,
})

describe('trading window', () => {
  it('uses the NYSE session for USA, in winter and summer', () => {
    for (const [now, start] of [['2026-12-01T17:00:00Z', '2026-12-01T14:30:00.000Z'], ['2026-07-01T17:00:00Z', '2026-07-01T13:30:00.000Z']]) {
      const w = initialWindow('usa', new Date(now))
      expect(new Date(w.start).toISOString()).toBe(start)
      expect(new Date(w.end).getTime() - new Date(w.start).getTime()).toBe(6.5 * 3600e3)
    }
  })
  it('is blank everywhere else', () => {
    expect(initialWindow('nuam')).toEqual({ start: '', end: '' })
    expect(initialWindow(undefined)).toEqual({ start: '', end: '' })
  })
  it('names the time zone', () => {
    expect(timeZoneLabel()).toContain(Intl.DateTimeFormat().resolvedOptions().timeZone)
  })
})

describe('symbols the trader entered', () => {
  const key = (env = 'usa', source = 'file:a', cls = 'Demo', legs = [leg('A')]) => strategyKey(env, source, cls, legs)

  it('are kept for the same strategy and legs, over the default', () => {
    const entered = { key: key(), symbols: { A: 'SPY' } }
    expect(restoreSymbols(entered, key(), [leg('A', 'AAPL')]).legs[0].symbol).toBe('SPY')
    expect(restoreSymbols(entered, key(), [leg('A')]).legs[0].symbol).toBe('SPY')
  })
  it('are forgotten for another environment, source, class or set of legs', () => {
    const entered = { key: key(), symbols: { A: 'SPY' } }
    for (const other of [key('nuam'), key('usa', 'file:b'), key('usa', 'new:1'), key('usa', 'file:a', 'Other'),
      key('usa', 'file:a', 'Demo', [leg('A'), leg('B')])]) {
      const result = restoreSymbols(entered, other, [leg('A', 'AAPL')])
      expect(result.legs[0].symbol).toBe('AAPL')
      // and they don't come back if the first strategy is opened again
      expect(restoreSymbols(result.entered, key(), [leg('A')]).legs[0].symbol).toBe('')
    }
  })
  it('that were cleared go back to the default', () => {
    expect(restoreSymbols({ key: key(), symbols: { A: '' } }, key(), [leg('A', 'AAPL')]).legs[0].symbol).toBe('AAPL')
    expect(restoreSymbols(NO_ENTERED_SYMBOLS, key(), [leg('A', 'AAPL')]).legs[0].symbol).toBe('AAPL')
  })
})

describe('max_loss', () => {
  it('starts blank outside USA, so the default of 1000 is never used', () => {
    expect(initialParams('nuam', [maxLoss(1000)])[0].value).toBe('')
    expect(initialParams(undefined, [maxLoss(1000)])[0].value).toBe('')
    expect(initialParams('usa', [maxLoss(1000)])[0].value).toBe(1000)
  })
  it('must be a number above 0', () => {
    expect(maxLossAmount([maxLoss(0.5)])).toBe(0.5)
    for (const bad of ['', '500', 0, -1, NaN, Infinity, true]) expect(maxLossAmount([maxLoss(bad)])).toBeNull()
    expect(maxLossAmount([])).toBeNull()
  })
  it('sends empty number boxes as null and leaves other values alone', () => {
    expect(paramValues([maxLoss(''), { name: 'n', type: 'int', value: 5 }, { name: 's', type: 'str', value: '' }]))
      .toEqual({ max_loss: null, n: 5, s: '' })
  })
  it('needs confirming again if the amount, currency or any symbol changes', () => {
    const legs = [leg('A', 'X'), leg('B', 'Y')]
    const base = confirmationKey(legs, 500, 'CLP')
    expect(confirmationKey([leg('A', ' X '), leg('B', 'Y')], 500, 'CLP')).toBe(base)
    for (const changed of [confirmationKey(legs, 501, 'CLP'), confirmationKey(legs, 500, 'USD'),
      confirmationKey([leg('A', 'X'), leg('B', 'Z')], 500, 'CLP'), confirmationKey([leg('A', 'Y'), leg('B', 'X')], 500, 'CLP')]) {
      expect(changed).not.toBe(base)
    }
  })
  it('confirmation has the unconverted amount and the symbols in leg order', () => {
    expect(buildConfirmation([leg('A', ' CALICHERAA'), leg('B', 'AGUAS-A')], 500000, 'CLP'))
      .toEqual({ amount: 500000, currency: 'CLP', symbols: ['CALICHERAA', 'AGUAS-A'] })
  })
})

describe('formProblems', () => {
  it('allows a complete NUAM form', () => expect(formProblems(form())).toEqual([]))

  it.each<[string, Partial<FormState>, string]>([
    ['no legs', { legs: [] }, 'at least one leg'],
    ['no start', { start: '' }, 'start and end'],
    ['no end', { end: '' }, 'start and end'],
    ['same times', { end: '2026-12-01T09:30' }, 'after the start'],
    ['end before start', { end: '2026-12-01T09:00' }, 'after the start'],
    ['no max_loss setting', { params: [] }, 'no max_loss setting'],
    ['blank max_loss', { params: [maxLoss('')] }, 'above 0'],
    ['no currency', { currency: '' }, 'currency'],
    ['other currency', { currency: 'EUR' }, 'currency'],
    ['not confirmed', { confirmed: false }, 'Confirm'],
  ])('blocks NUAM but not USA: %s', (_name, changes, message) => {
    expect(formProblems(form(changes)).join()).toContain(message)
    expect(formProblems(form({ ...changes, environmentId: 'usa' }))).toEqual([])
  })

  it.each(['usa', 'nuam'])('needs every symbol, an environment and a supervisor (%s)', environmentId => {
    expect(formProblems(form({ environmentId, legs: [leg('A', 'X'), leg('B', ' ')] })).join()).toContain('every leg')
    expect(formProblems(form({ environmentId, supervisorId: '' })).join()).toContain('Choose an environment')
    expect(formProblems(form({ environmentId: undefined })).join()).toContain('Choose an environment')
  })
})
