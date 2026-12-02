// Rules for the submit form. The backend checks all of this again
// (backend/order_safety.py), so the form can't be used to get around it.

export interface LegParam { leg_id: string; symbol: string; quantity: number; side: string; tif: string }
export interface ConfigParam { name: string; type: 'int' | 'float' | 'bool' | 'str'; value: string | number | boolean }

/** What the trader confirmed. Only sent to Studio's backend, never to the orchestrator. */
export interface MaxLossConfirmation { amount: number; currency: string; symbols: string[] }

export const NUAM_CURRENCIES = ['CLP', 'USD'] as const

// ── Trading window ──────────────────────────────────────────────────────

/** Today's NYSE session (09:30-16:00 ET), as datetime-local values in the browser's time zone. */
function nyseWindow(now: Date): { start: string; end: string } {
  const toLocal = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
  const etDate = now.toLocaleDateString('en-CA', { timeZone: 'America/New_York' }) // YYYY-MM-DD
  const etOffset = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', timeZoneName: 'shortOffset' })
    .formatToParts(now).find(p => p.type === 'timeZoneName')?.value ?? 'GMT-4'
  const offsetHours = parseInt(etOffset.replace('GMT', '') || '-4') // e.g. -4 for EDT
  const [y, mo, d] = etDate.split('-').map(Number)
  return {
    start: toLocal(new Date(Date.UTC(y, mo - 1, d, 9 - offsetHours, 30))),
    end: toLocal(new Date(Date.UTC(y, mo - 1, d, 16 - offsetHours, 0))),
  }
}

/** NYSE hours for USA only. Anywhere else starts blank, because hours are never guessed. */
export function initialWindow(environmentId: string | undefined, now = new Date()): { start: string; end: string } {
  return environmentId === 'usa' ? nyseWindow(now) : { start: '', end: '' }
}

/** The browser's time zone, such as "America/New_York, EST". The form's times use it. */
export function timeZoneLabel(now = new Date()): string {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
  const short = new Intl.DateTimeFormat('en-US', { timeZoneName: 'short' })
    .formatToParts(now).find(p => p.type === 'timeZoneName')?.value
  return [zone, short].filter(Boolean).join(', ') || 'local time'
}

// ── Symbols the trader entered ──────────────────────────────────────────

/** Symbols typed for one strategy, so reopening its form doesn't lose them. */
export interface EnteredSymbols { key: string; symbols: Record<string, string> }

export const NO_ENTERED_SYMBOLS: EnteredSymbols = { key: '', symbols: {} }

/**
 * Identifies "the same strategy with the same legs". `source` changes when
 * different code is loaded or generated, but not with Fix Code. The class name
 * isn't enough on its own: two strategies can share one.
 */
export function strategyKey(environmentId: string, source: string, className: string, legs: LegParam[]): string {
  return JSON.stringify([environmentId, source, className, legs.map(l => l.leg_id)])
}

/** Put entered symbols back if it's the same strategy. Otherwise, forget them. */
export function restoreSymbols(
  entered: EnteredSymbols, key: string, legs: LegParam[],
): { entered: EnteredSymbols; legs: LegParam[] } {
  if (entered.key !== key) return { entered: { key, symbols: {} }, legs }
  return { entered, legs: legs.map(l => ({ ...l, symbol: entered.symbols[l.leg_id] || l.symbol })) }
}

// ── Parameters and the loss limit ───────────────────────────────────────

/** Outside USA, max_loss starts blank so a default in the code can't be confirmed by accident. */
export function initialParams(environmentId: string | undefined, params: ConfigParam[]): ConfigParam[] {
  if (environmentId === 'usa') return params
  return params.map(p => (p.name === 'max_loss' ? { ...p, value: '' } : p))
}

/** Values to submit. An empty number box is sent as null, as before. */
export function paramValues(params: ConfigParam[]): Record<string, unknown> {
  return Object.fromEntries(params.map(p => [
    p.name, (p.type === 'int' || p.type === 'float') && p.value === '' ? null : p.value,
  ]))
}

/** max_loss if it's a number above 0, otherwise null. */
export function maxLossAmount(params: ConfigParam[]): number | null {
  const value = params.find(p => p.name === 'max_loss')?.value
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null
}

/** Everything a confirmation covers. If this changes, it must be confirmed again. */
export function confirmationKey(legs: LegParam[], amount: number | null, currency: string): string {
  return JSON.stringify([legs.map(l => [l.leg_id, l.symbol.trim()]), amount, currency])
}

export function buildConfirmation(legs: LegParam[], amount: number, currency: string): MaxLossConfirmation {
  return { amount, currency, symbols: legs.map(l => l.symbol.trim()) }
}

// ── Checks ──────────────────────────────────────────────────────────────

export interface FormState {
  environmentId: string | undefined
  supervisorId: string
  legs: LegParam[]
  params: ConfigParam[]
  start: string
  end: string
  currency: string
  confirmed: boolean
}

/** Why Submit is blocked. Empty means it's allowed. */
export function formProblems(f: FormState): string[] {
  const problems: string[] = []
  if (!f.environmentId || !f.supervisorId) {
    problems.push('Choose an environment at the top of the page before submitting.')
  }
  if (f.legs.some(l => !l.symbol.trim())) problems.push('Enter a symbol for every leg before submitting.')
  if (f.environmentId !== 'nuam') return problems

  if (f.legs.length === 0) problems.push('NUAM needs at least one leg with a symbol.')
  if (!f.start || !f.end) {
    problems.push('Enter a start and end time. NUAM has no default trading hours.')
  } else if (!(new Date(f.end).getTime() > new Date(f.start).getTime())) {
    problems.push('The end time must be after the start time.')
  }
  if (!f.params.some(p => p.name === 'max_loss')) {
    problems.push("This strategy has no max_loss setting, so it can't be submitted to NUAM.")
  } else if (maxLossAmount(f.params) === null) {
    problems.push('Enter a max_loss above 0.')
  } else if (!(NUAM_CURRENCIES as readonly string[]).includes(f.currency)) {
    problems.push('Choose the currency for max_loss.')
  } else if (!f.confirmed) {
    problems.push('Confirm the max_loss amount and currency.')
  }
  return problems
}
