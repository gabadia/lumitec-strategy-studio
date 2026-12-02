import type { MoneyField } from '../lib/eventFields'
import { MIXED_TITLE } from '../lib/money'
import Money from './Money'

/** An event's amounts and prices, each in its own currency. */
export default function EventMoney({ fields, mixed }: { fields: MoneyField[]; mixed: boolean }) {
  if (fields.length === 0 && !mixed) return null
  return (
    <div style={{ marginTop: 2, fontSize: 10, fontFamily: 'var(--font-mono)', lineHeight: 1.5, color: 'var(--text)' }}>
      {mixed && <div role="alert" style={{ color: 'var(--yellow)' }}>⚠ {MIXED_TITLE}</div>}
      <div style={{ display: 'flex', flexWrap: 'wrap', columnGap: 12 }}>
        {fields.map((f, i) => (
          <span key={`${f.label}-${i}`}>
            <span style={{ color: 'var(--text-dim)' }}>{f.label}: </span>
            {f.kind === 'amount' ? <Money amount={f.amount} currency={f.currency} /> : f.text}
          </span>
        ))}
      </div>
    </div>
  )
}
