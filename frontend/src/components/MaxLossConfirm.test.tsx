import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import MaxLossConfirm from './MaxLossConfirm'

const view = (changes = {}) => renderToStaticMarkup(
  <MaxLossConfirm
    amount={1234567.5} currency="CLP" symbols={['CALICHERAA', 'AGUAS-A']} confirmed={false}
    onCurrencyChange={() => {}} onConfirmChange={() => {}} {...changes}
  />,
)

describe('MaxLossConfirm', () => {
  it('shows exactly what is being confirmed, without converting or rounding it', () => {
    expect(view()).toContain('1,234,567.5 CLP')
    expect(view()).toContain('CALICHERAA, AGUAS-A')
    expect(view()).not.toContain('$')
    expect(view()).not.toMatch(/type="checkbox"[^>]*disabled/)
  })
  it('cannot be confirmed until everything is entered', () => {
    for (const missing of [{ amount: null }, { currency: '' }, { symbols: [] }, { symbols: ['A', ''] }]) {
      const html = view({ ...missing, confirmed: true })
      expect(html).toMatch(/type="checkbox"[^>]*disabled/)
      expect(html).not.toContain('checked')
    }
  })
  it('only offers CLP and USD, with neither chosen at first', () => {
    const html = view({ currency: '' })
    expect([...html.matchAll(/<option value="([^"]*)"/g)].map(m => m[1])).toEqual(['', 'CLP', 'USD'])
  })
})
