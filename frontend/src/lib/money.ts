// Currency-aware formatting for P&L amounts and prices.
// The backend never converts or sums across currencies, and neither does the UI.

export type Ccy = string | null | undefined

export const MIXED = 'MIXED'
export const MIXED_TITLE = 'Legs trade in different currencies; P&L is not meaningful'

const SUPPORTED: Set<string> | null = (() => {
  try {
    const fn = (Intl as any).supportedValuesOf
    return typeof fn === 'function' ? new Set<string>(fn('currency')) : null
  } catch {
    return null
  }
})()

function isKnownCurrency(code: string): boolean {
  if (SUPPORTED) return SUPPORTED.has(code)
  // Old runtimes without supportedValuesOf: accept anything Intl will format
  try { new Intl.NumberFormat('en-US', { style: 'currency', currency: code }); return true } catch { return false }
}

/** Minor-unit decimals for a currency (CLP 0, USD 2), or undefined if Intl doesn't know it. */
export function currencyDecimals(code: string): number | undefined {
  if (!isKnownCurrency(code)) return undefined
  return new Intl.NumberFormat('en-US', { style: 'currency', currency: code })
    .resolvedOptions().maximumFractionDigits
}

const plain = (n: number) =>
  n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

export interface MoneyText {
  text: string
  mixed: boolean
  title?: string
}

/** Format a P&L / notional amount in its own currency. Never assumes "$" or USD. */
export function formatMoney(amount: number | null | undefined, currency: Ccy): MoneyText {
  if (amount == null || !Number.isFinite(Number(amount))) return { text: '—', mixed: false }
  const n = Number(amount)

  if (!currency) return { text: plain(n), mixed: false }                     // unlabelled: as today, no symbol
  if (currency === MIXED) return { text: plain(n), mixed: true, title: MIXED_TITLE }

  if (isKnownCurrency(currency)) {
    const text = new Intl.NumberFormat('en-US', {
      style: 'currency', currency, currencyDisplay: 'code',
    }).format(n).replace(/ /g, ' ')
    return { text, mixed: false }
  }
  return { text: `${n.toLocaleString('en-US', { maximumFractionDigits: 8 })} ${currency}`, mixed: false }
}

/** Decimals carried by a price string such as Nautilus's "1234.500" -> 3. */
export function decimalsOf(px: unknown): number | undefined {
  if (typeof px !== 'string') return undefined
  const m = px.trim().match(/^-?\d+(?:\.(\d+))?$/)
  return m ? (m[1]?.length ?? 0) : undefined
}

/**
 * Format a price using the instrument's price precision, NOT the currency's decimals
 * (XSGO CLP prices have 3). Unknown precision -> up to 4 decimals, trailing zeros trimmed.
 * Appends the currency code when known, e.g. "1,234.500 CLP".
 */
export function formatPrice(px: number | string | null | undefined, precision?: number, currency?: Ccy): string {
  if (px == null || px === '') return '—'
  const n = Number(px)
  if (!Number.isFinite(n)) return '—'
  const opts: Intl.NumberFormatOptions = precision != null
    ? { minimumFractionDigits: precision, maximumFractionDigits: precision }
    : { minimumFractionDigits: 0, maximumFractionDigits: 4 }
  const text = n.toLocaleString('en-US', opts)
  return currency && currency !== MIXED ? `${text} ${currency}` : text
}

export interface GroupedPnl {
  byCurrency: Map<string, number>  // one sum per currency, never across them
  unlabelled: number               // count of items with no currency (excluded from sums)
  mixed: number                    // count of MIXED items (excluded from sums)
}

export function groupPnlByCurrency(items: Iterable<{ pnl: number | null | undefined; currency: Ccy }>): GroupedPnl {
  const byCurrency = new Map<string, number>()
  let unlabelled = 0
  let mixed = 0
  for (const { pnl, currency } of items) {
    if (pnl == null || !Number.isFinite(Number(pnl))) continue
    if (!currency) { unlabelled++; continue }
    if (currency === MIXED) { mixed++; continue }
    byCurrency.set(currency, (byCurrency.get(currency) ?? 0) + Number(pnl))
  }
  return { byCurrency, unlabelled, mixed }
}

/** "CLP 1,234,000 · USD 5,210.00" (currencies sorted by code), or "—" when empty. */
export function formatGroupedPnl(g: GroupedPnl): string {
  const parts = [...g.byCurrency.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([ccy, sum]) => formatMoney(sum, ccy).text)
  return parts.length ? parts.join(' · ') : '—'
}
