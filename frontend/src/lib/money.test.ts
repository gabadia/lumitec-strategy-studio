import { describe, it, expect } from 'vitest'
import {
  formatMoney, formatPrice, decimalsOf, currencyDecimals,
  groupPnlByCurrency, formatGroupedPnl, MIXED_TITLE,
} from './money'

describe('formatMoney', () => {
  it('CLP shows 0 decimals', () => {
    expect(formatMoney(12345.4, 'CLP').text).toBe('CLP 12,345')
    expect(formatMoney(-1200, 'CLP').text).toBe('-CLP 1,200')
    expect(currencyDecimals('CLP')).toBe(0)
  })
  it('USD shows 2 decimals', () => {
    expect(formatMoney(5210, 'USD').text).toBe('USD 5,210.00')
    expect(currencyDecimals('USD')).toBe(2)
  })
  it('null or missing currency shows a plain number, no code, no "$"', () => {
    for (const c of [null, undefined, '']) {
      const { text, mixed } = formatMoney(1234.5, c)
      expect(text).toBe('1,234.50')
      expect(text).not.toMatch(/\$|USD/)
      expect(mixed).toBe(false)
    }
  })
  it('MIXED is flagged and not formatted as a currency', () => {
    const m = formatMoney(1234.5, 'MIXED')
    expect(m.mixed).toBe(true)
    expect(m.title).toBe(MIXED_TITLE)
    expect(m.text).toBe('1,234.50')
    expect(m.text).not.toMatch(/MIXED|[A-Z]{3}/)
  })
  it('a code Intl does not know uses "<amount> <CODE>"', () => {
    expect(formatMoney(12.5, 'XYZ').text).toBe('12.5 XYZ')     // well-formed but not ISO 4217
    expect(formatMoney(12.5, 'XYZ1').text).toBe('12.5 XYZ1')   // malformed
    expect(currencyDecimals('XYZ')).toBeUndefined()
  })
  it('missing amount shows a dash', () => {
    expect(formatMoney(null, 'CLP').text).toBe('—')
    expect(formatMoney(NaN, 'USD').text).toBe('—')
  })
})

describe('formatPrice', () => {
  it('uses the instrument precision, not the currency decimals', () => {
    expect(formatPrice(1234.5, 3, 'CLP')).toBe('1,234.500 CLP')
    expect(formatPrice('1234.567', 3, 'CLP')).toBe('1,234.567 CLP')
  })
  it('unknown precision: up to 4 decimals, trailing zeros trimmed', () => {
    expect(formatPrice(101.123456)).toBe('101.1235')
    expect(formatPrice(101.5)).toBe('101.5')
  })
  it('no currency, no code; MIXED gets no code', () => {
    expect(formatPrice(10.25, 2, null)).toBe('10.25')
    expect(formatPrice(10.25, 2, 'MIXED')).toBe('10.25')
    expect(formatPrice(undefined, 2, 'USD')).toBe('—')
  })
})

describe('decimalsOf', () => {
  it('reads the precision of a price string', () => {
    expect(decimalsOf('1234.500')).toBe(3)
    expect(decimalsOf('274')).toBe(0)
    expect(decimalsOf(1234.5)).toBeUndefined()
    expect(decimalsOf('abc')).toBeUndefined()
  })
})

describe('groupPnlByCurrency', () => {
  const items = [
    { pnl: 1_000_000, currency: 'CLP' },
    { pnl: 234_000, currency: 'CLP' },
    { pnl: 5000, currency: 'USD' },
    { pnl: 210, currency: 'USD' },
    { pnl: 999, currency: null },
    { pnl: 7, currency: undefined },
    { pnl: 42, currency: 'MIXED' },
    { pnl: null, currency: 'USD' },
  ]
  it('never sums CLP and USD together', () => {
    const g = groupPnlByCurrency(items)
    expect(g.byCurrency.get('CLP')).toBe(1_234_000)
    expect(g.byCurrency.get('USD')).toBe(5210)
    expect([...g.byCurrency.keys()].sort()).toEqual(['CLP', 'USD'])
  })
  it('counts unlabelled and MIXED separately, outside the sums', () => {
    const g = groupPnlByCurrency(items)
    expect(g.unlabelled).toBe(2)
    expect(g.mixed).toBe(1)
  })
  it('formats one figure per currency', () => {
    expect(formatGroupedPnl(groupPnlByCurrency(items))).toBe('CLP 1,234,000 · USD 5,210.00')
    expect(formatGroupedPnl(groupPnlByCurrency([]))).toBe('—')
  })
})
