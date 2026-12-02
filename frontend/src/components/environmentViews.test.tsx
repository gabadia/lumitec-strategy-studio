import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../auth/cognito', () => ({ authHeaders: () => ({}) }))

import EnvironmentSwitcher from './EnvironmentSwitcher'
import { RunFactsView } from './RunFacts'
import { runLabel } from './RunPanel'

const USA = { id: 'usa', label: 'USA', account_id: 'USA_001', trader_id: 'T', supervisor_ids: ['USA-1'] }
const NUAM = { id: 'nuam', label: 'NUAM', account_id: 'NUAM_001', trader_id: 'T', supervisor_ids: ['NUAM-TEST-1'] }

function switcher(overrides = {}) {
  return renderToStaticMarkup(
    <EnvironmentSwitcher
      status="ready" error={null} available={[USA, NUAM]} active={USA} problem={null}
      blockedReason={null} unsavedCode={false} onRetry={() => {}} onChoose={() => {}} {...overrides}
    />,
  )
}

describe('EnvironmentSwitcher', () => {
  it('can be changed when nothing is in progress, and is locked otherwise', () => {
    expect(switcher()).not.toMatch(/<select[^>]*disabled/)
    const locked = switcher({ blockedReason: 'Wait for the run' })
    expect(locked).toMatch(/<select[^>]*disabled/)
    expect(locked).toContain('Wait for the run')
  })
  it('asks for a choice, which is never locked', () => {
    const html = switcher({ active: null, problem: 'Choose one', blockedReason: 'Wait for the run' })
    expect(html).toContain('Choose one')
    expect(html).toContain('Choose…')
    expect(html).not.toMatch(/<select[^>]*disabled/)
  })
  it('shows loading, errors with a retry, and having none', () => {
    expect(switcher({ status: 'loading', active: null })).toContain('Loading')
    expect(switcher({ status: 'error', error: 'HTTP 503', active: null })).toMatch(/HTTP 503.*Retry/)
    const none = switcher({ available: [], active: null, problem: 'No environments' })
    expect(none).toContain('No environments')
    expect(none).not.toContain('<select')
  })
})

describe('past runs', () => {
  const run = { strategy_id: 'S-1-USA_001', stored_at: null, event_count: 5 }
  const facts = { strategy_id: 'S-1-USA_001', ended: true, last_event_id: 1, warnings: [], facts: [] }

  it('menu shows the saved environment, or that it was not recorded', () => {
    expect(runLabel({ ...run, environment: 'nuam', supervisor_id: 'NUAM-TEST-1' })).toContain('NUAM / NUAM-TEST-1')
    // The ID ends in USA_001, but that must not be used as a guess
    const old = runLabel({ ...run, environment: null, supervisor_id: null })
    expect(old).toContain('environment not recorded')
    expect(old).not.toContain('— USA')
  })
  it('facts show it too', () => {
    const view = (environment: string | null, supervisor_id: string | null) =>
      renderToStaticMarkup(<RunFactsView data={{ ...facts, environment, supervisor_id }} error={null} />)
    expect(view('usa', 'USA-1')).toContain('RUN ENVIRONMENT: USA / USA-1')
    expect(view(null, null)).toContain('RUN ENVIRONMENT: environment not recorded')
  })
})
