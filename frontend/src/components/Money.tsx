import React from 'react'
import { formatMoney, Ccy } from '../lib/money'

/** The single way P&L / money amounts are rendered in the desk. */
export function Money({ amount, currency, className }: {
  amount: number | null | undefined
  currency: Ccy
  className?: string
}) {
  const m = formatMoney(amount, currency)
  return (
    <span className={className} title={m.title} style={{ whiteSpace: 'nowrap' }}>
      {m.mixed && <span style={{ color: '#f59e0b', marginRight: 4 }} aria-label="warning">⚠</span>}
      {m.text}
    </span>
  )
}

export default Money
