import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../auth/cognito', () => ({ authHeaders: () => ({}) }))

import { extractEventFields } from '../lib/eventFields'
import { MIXED_TITLE } from '../lib/money'
import EventMoney from './EventMoney'
import { RunFactsView } from './RunFacts'

const view = (raw: Record<string, unknown>) => {
  const { money, mixed } = extractEventFields(raw)
  return renderToStaticMarkup(<EventMoney fields={money} mixed={mixed} />)
}

describe('EventMoney', () => {
  it('shows amounts and prices with their currency', () => {
    const html = view({ type: 'strategy.update', total_pnl: -1200, avg_fill_price: 649.995, currency: 'CLP' })
    expect(html).toContain('-CLP 1,200')
    expect(html).toContain('649.995 CLP')
    expect(html).not.toContain('role="alert"')
  })
  it('warns about MIXED, even if there are no amounts', () => {
    for (const raw of [{ total_pnl: 5, currency: 'MIXED' }, { currency: 'MIXED' }]) {
      const html = view({ type: 'strategy.update', ...raw })
      expect(html).toContain('role="alert"')
      expect(html).toContain(MIXED_TITLE.replace('&', '&amp;'))
    }
  })
  it('adds nothing to events without money', () => {
    expect(view({ type: 'order.accepted', order: { client_order_id: 'O-1' } })).toBe('')
  })
})

describe('RunFactsView', () => {
  it('shows a row for each currency, even if labels repeat', () => {
    const fact = (label: string, value: string) => ({ section: 'P&L', label, value, note: '', available: true })
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    const html = renderToStaticMarkup(<RunFactsView error={null} data={{
      strategy_id: 'S', environment: 'nuam', supervisor_id: 'N', ended: true, last_event_id: 1, warnings: [],
      facts: [fact('Realized (CLP)', 'CLP 12,345'), fact('Realized (USD)', 'USD 5.00'), fact('Same', '1'), fact('Same', '2')],
    }} />)
    expect(html).toContain('CLP 12,345')
    expect(html).toContain('USD 5.00')
    expect(html.match(/>Same</g)).toHaveLength(2)
    expect(error).not.toHaveBeenCalled()
    error.mockRestore()
  })
})
