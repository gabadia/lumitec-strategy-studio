// Picks what the event feed shows for one event. Money fields come first and
// don't count towards the limit, so other fields can't push them out.
// Currencies come only from the event itself; there's never a default.

import { MIXED, decimalsOf, formatPrice, type Ccy } from './money'

type Fields = Record<string, unknown>

export type MoneyField =
  | { label: string; kind: 'amount'; amount: number; currency: Ccy }
  | { label: string; kind: 'price'; text: string }

export interface EventFields {
  money: MoneyField[]
  /** An amount or price is marked MIXED, so it has no real currency. */
  mixed: boolean
  /** Everything else, as before. */
  text: string
}

const MAX_OTHER_FIELDS = 8

const HIDDEN = new Set([
  'event_type', 'type', 'strategy_id', 'supervisor_id', 'timestamp', 'termination_type',
  // nanosecond timestamps & sequence numbers — noise in the feed
  'ts_event', 'ts_started', 'ts_opened', 'ts_completed', 'seq', 'event_level',
  // stop_reason is rendered separately with its own highlight
  'stop_reason',
])

const AMOUNTS = ['realized_pnl', 'unrealized_pnl', 'total_pnl', 'cumulative_realized_pnl', 'commission']
const PRICES = ['last_px', 'avg_px', 'avg_fill_price', 'avg_px_open', 'avg_px_close', 'open_avg_px', 'close_avg_px', 'avg_open_px']

const isObject = (v: unknown): v is Fields => typeof v === 'object' && v !== null && !Array.isArray(v)

function currencyOf(source: Fields): Ccy {
  return typeof source.currency === 'string' && source.currency.trim() ? source.currency.trim().toUpperCase() : null
}

/**
 * A price exactly as it was received. Text such as "55.120" keeps its decimals.
 * A number has already lost any trailing zeros, so none are added back. The
 * currency's own decimals are never used: a CLP price can have 3.
 */
export function priceText(px: unknown, currency: Ccy): string | null {
  const decimals = decimalsOf(px)
  if (decimals !== undefined) return formatPrice(px as string, decimals, currency)
  if (typeof px !== 'number' || !Number.isFinite(px)) return null
  const text = px.toLocaleString('en-US', { maximumFractionDigits: 20 })
  return currency && currency !== MIXED ? `${text} ${currency}` : text
}

/** Money fields in one object, using that object's own currency. */
function moneyIn(source: Fields, prefix = ''): MoneyField[] {
  const currency = currencyOf(source)
  const fields: MoneyField[] = []
  for (const key of AMOUNTS) {
    const raw = source[key]
    if (raw == null || raw === '' || typeof raw === 'boolean') continue
    const amount = Number(raw)
    if (!Number.isFinite(amount) || (key === 'commission' && amount === 0)) continue
    fields.push({ label: prefix + key, kind: 'amount', amount, currency })
  }
  for (const key of PRICES) {
    // 0 means "no price yet"
    if (Number(source[key]) === 0) continue
    const text = priceText(source[key], currency)
    if (text !== null) fields.push({ label: prefix + key, kind: 'price', text })
  }
  return fields
}

function moneyFields(eventType: string, data: Fields): { money: MoneyField[]; mixed: boolean; used: Set<string> } {
  // The object that holds this event's amounts and their currency
  const nested = eventType.startsWith('order.') ? data.order : eventType.startsWith('position.') ? data.position : null
  if (isObject(nested)) {
    return { money: moneyIn(nested), mixed: currencyOf(nested) === MIXED, used: new Set() }
  }

  const money = moneyIn(data)
  let mixed = currencyOf(data) === MIXED
  const used = new Set([...AMOUNTS, ...PRICES])
  if (money.length > 0 && currencyOf(data)) used.add('currency')

  // Each leg has its own currency, which can be different from the strategy's
  const legs = Array.isArray(data.leg_details) ? data.leg_details.filter(isObject) : []
  for (const [i, leg] of legs.entries()) {
    const id = String(leg.leg_id ?? i + 1)
    if (currencyOf(leg) === MIXED) mixed = true
    money.push(...moneyIn({
      currency: leg.currency, cumulative_realized_pnl: leg.cumulative_realized_pnl, avg_px: leg.avg_px,
    }, `leg ${id} `))
  }
  return { money, mixed, used }
}

export function extractEventFields(raw: Fields): EventFields {
  const data = isObject(raw.data) ? raw.data : raw
  const eventType = String(raw.type ?? raw.event_type ?? '')

  // Reasoning events: show message + context from nested reasoning object
  if (eventType.startsWith('strategy.reasoning.') && isObject(data.reasoning)) {
    const { message, context } = data.reasoning
    const parts: string[] = []
    if (message != null && message !== '') parts.push(String(message))
    const ctx = context == null ? '' : typeof context === 'string' ? context : JSON.stringify(context)
    if (ctx) parts.push(ctx.length > 120 ? ctx.slice(0, 120) + '…' : ctx)
    return { money: [], mixed: false, text: parts.join('  |  ') }
  }

  const { money, mixed, used } = moneyFields(eventType, data)
  const text = Object.entries(data)
    .filter(([key]) => !HIDDEN.has(key) && !used.has(key))
    .slice(0, MAX_OTHER_FIELDS)
    .map(([key, value]) => {
      const shown = typeof value === 'object' ? JSON.stringify(value) : String(value)
      return `${key}: ${shown.length > 80 ? shown.slice(0, 80) + '…' : shown}`
    })
    .join('  |  ')
  return { money, mixed, text }
}
