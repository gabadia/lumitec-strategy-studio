import { describe, expect, it } from 'vitest'
import { extractEventFields, priceText, type MoneyField } from './eventFields'
import { formatMoney } from './money'

const shown = (fields: MoneyField[]) => Object.fromEntries(
  fields.map(f => [f.label, f.kind === 'amount' ? formatMoney(f.amount, f.currency).text : f.text]))
const money = (raw: Record<string, unknown>) => shown(extractEventFields(raw).money)

describe('priceText', () => {
  it('keeps the decimals of a price sent as text', () => {
    expect(priceText('55.120', 'CLP')).toBe('55.120 CLP')
    expect(priceText('1234.500', null)).toBe('1,234.500')
  })
  it('shows a number as received, without adding zeros or using the currency decimals', () => {
    expect(priceText(649.995, 'CLP')).toBe('649.995 CLP')
    expect(priceText(350.9, 'USD')).toBe('350.9 USD')
    expect(priceText(350.8641767184036, 'USD')).toBe('350.8641767184036 USD')
  })
  it('never labels MIXED, and ignores values that are not prices', () => {
    expect(priceText(5, 'MIXED')).toBe('5')
    for (const bad of [null, undefined, '', 'abc', NaN, Infinity, true, {}]) expect(priceText(bad, 'USD')).toBeNull()
  })
})

describe('order.fill', () => {
  // The real format: the price and currency are inside `order`
  const fill = (order: Record<string, unknown>) => ({
    type: 'order.fill', symbol: 'CHILE', position: null, order: { client_order_id: 'O-1', last_qty: 100, ...order },
  })
  it('uses the nested price and currency', () => {
    expect(money(fill({ last_px: '649.995', currency: 'CLP', commission: 0 }))).toEqual({ last_px: '649.995 CLP' })
    expect(money(fill({ last_px: 350.95, currency: 'USD', commission: 1.5 })))
      .toEqual({ commission: 'USD 1.50', last_px: '350.95 USD' })
  })
  it('does not borrow a currency from outside the order', () => {
    expect(money({ ...fill({ last_px: 5.25 }), currency: 'USD' })).toEqual({ last_px: '5.25' })
  })
  it('works inside a data envelope', () => {
    expect(money({ type: 'order.fill', data: { order: { last_px: '1.50', currency: 'USD' } } })).toEqual({ last_px: '1.50 USD' })
  })
  it('handles other order events and a missing order', () => {
    expect(money({ type: 'order.accepted', order: { client_order_id: 'O-1' } })).toEqual({})
    expect(money({ type: 'order.fill', order: null })).toEqual({})
  })
})

describe('leg, position and strategy events', () => {
  it('use their own currency, and show avg_px as received', () => {
    expect(money({ type: 'leg.partial', leg_id: 'A', avg_px: 55.1234567, last_px: 55.12, currency: 'CLP' }))
      .toEqual({ avg_px: '55.1234567 CLP', last_px: '55.12 CLP' })
    expect(money({ type: 'position.update', order: {}, position: { realized_pnl: 5, avg_px_open: 350.11, avg_px_close: 0, currency: 'USD' } }))
      .toEqual({ realized_pnl: 'USD 5.00', avg_px_open: '350.11 USD' })
  })
  it("show each leg's currency, which can differ from the strategy's", () => {
    const result = extractEventFields({
      type: 'strategy.update', realized_pnl: 1200.4, total_pnl: 1200.4, unrealized_pnl: 0, currency: 'CLP',
      leg_details: [
        { leg_id: 'A', currency: 'CLP', avg_px: 649.995, cumulative_realized_pnl: 1200.4 },
        { leg_id: 'B', currency: 'USD', avg_px: 12.5, cumulative_realized_pnl: 0 },
        { leg_id: 'C', currency: null, avg_px: 0, cumulative_realized_pnl: 3 },
        null,
      ],
    })
    expect(shown(result.money)).toEqual({
      realized_pnl: 'CLP 1,200', unrealized_pnl: 'CLP 0', total_pnl: 'CLP 1,200',
      'leg A cumulative_realized_pnl': 'CLP 1,200', 'leg A avg_px': '649.995 CLP',
      'leg B cumulative_realized_pnl': 'USD 0.00', 'leg B avg_px': '12.5 USD',
      'leg C cumulative_realized_pnl': '3.00',
    })
    expect(result.mixed).toBe(false)
  })
  it('show plain numbers when there is no currency, never "$" or USD', () => {
    for (const currency of [undefined, null, '', 5]) {
      const result = extractEventFields({ type: 'strategy.stopped', realized_pnl: 309.37, avg_fill_price: 350.5, currency })
      expect(shown(result.money)).toEqual({ realized_pnl: '309.37', avg_fill_price: '350.5' })
      expect(JSON.stringify(result)).not.toMatch(/\$|USD/)
    }
  })
})

describe('MIXED', () => {
  it('is flagged on strategy, leg and nested currencies', () => {
    expect(extractEventFields({ type: 'strategy.update', total_pnl: 5, currency: 'MIXED' }).mixed).toBe(true)
    expect(extractEventFields({ type: 'strategy.update', total_pnl: 5, currency: 'USD', leg_details: [{ currency: 'MIXED' }] }).mixed).toBe(true)
    expect(extractEventFields({ type: 'position.update', position: { realized_pnl: 5, currency: 'MIXED' } }).mixed).toBe(true)
  })
  it('is never used as a currency code', () => {
    expect(money({ type: 'strategy.update', total_pnl: 5, avg_fill_price: 2.5, currency: 'MIXED' }))
      .toEqual({ total_pnl: '5.00', avg_fill_price: '2.5' })
  })
})

describe('other fields', () => {
  it('cannot push money out, and are still limited to 8', () => {
    const extra = Object.fromEntries(Array.from({ length: 12 }, (_, i) => [`field${i}`, i]))
    const result = extractEventFields({ type: 'strategy.update', ...extra, total_pnl: 7, currency: 'USD' })
    expect(shown(result.money)).toEqual({ total_pnl: 'USD 7.00' })
    expect(result.text.split('  |  ')).toHaveLength(8)
    expect(result.text).not.toMatch(/total_pnl|currency/)
  })
  it('are the same as before for events without money', () => {
    expect(extractEventFields({ type: 'order.accepted', seq: 5, symbol: 'SPY', order: { a: 1 } }).text)
      .toBe('symbol: SPY  |  order: {"a":1}')
    expect(extractEventFields({ type: 'x', long: 'y'.repeat(100) }).text).toBe(`long: ${'y'.repeat(80)}…`)
    expect(extractEventFields({})).toEqual({ money: [], mixed: false, text: '' })
  })
  it('show reasoning messages unchanged, with nothing treated as money', () => {
    expect(extractEventFields({
      type: 'strategy.reasoning.act', reasoning: { message: 'BUY fill', context: "{'mtm_pnl': 5}" }, total_pnl: 1,
    })).toEqual({ money: [], mixed: false, text: "BUY fill  |  {'mtm_pnl': 5}" })
  })
})
