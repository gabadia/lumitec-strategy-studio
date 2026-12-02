import { NUAM_CURRENCIES } from '../lib/submission'

interface Props {
  amount: number | null
  currency: string
  symbols: string[]
  confirmed: boolean
  onCurrencyChange: (currency: string) => void
  onConfirmChange: (confirmed: boolean) => void
}

/** NUAM only. The amount is never converted. Any change clears the confirmation. */
export default function MaxLossConfirm({ amount, currency, symbols, confirmed, onCurrencyChange, onConfirmChange }: Props) {
  const ready = amount !== null && currency !== '' && symbols.length > 0 && symbols.every(Boolean)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 10px', border: '1px solid var(--yellow)', borderRadius: 4, fontSize: 11, color: 'var(--text)' }}>
      <div style={{ color: 'var(--yellow)', fontFamily: 'var(--font-mono)' }}>CONFIRM MAX LOSS</div>
      <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        Instrument currency
        <select
          aria-label="max_loss currency"
          value={currency}
          onChange={e => onCurrencyChange(e.target.value)}
          style={{ fontSize: 11, color: 'var(--text)', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 4 }}
        >
          <option value="">Choose…</option>
          {NUAM_CURRENCIES.map(c => <option key={c} value={c}>{c}</option>)}
        </select>
      </label>
      <label style={{ display: 'flex', alignItems: 'flex-start', gap: 6, opacity: ready ? 1 : 0.6 }}>
        <input
          type="checkbox" aria-label="Confirm max_loss" disabled={!ready} checked={ready && confirmed}
          onChange={e => onConfirmChange(e.target.checked)}
        />
        <span>
          {ready
            ? <>I confirm a max loss of <strong>{amount.toLocaleString('en-US', { maximumFractionDigits: 20 })} {currency}</strong> for {symbols.join(', ')}, and that every symbol trades in {currency}.</>
            : 'Enter max_loss, its currency and every symbol first.'}
        </span>
      </label>
    </div>
  )
}
