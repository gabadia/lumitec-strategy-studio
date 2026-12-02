// URLs for calls about one strategy. Each one names its environment, because
// the backend has no default.

const strategy = (id: string) => `/api/strategies/${encodeURIComponent(id)}`

export function stopUrl(strategyId: string, environment: string, supervisorId: string): string {
  return `${strategy(strategyId)}/stop?${new URLSearchParams({ environment, supervisor_id: supervisorId })}`
}

export function logsUrl(strategyId: string, environment: string, supervisorId: string, since: string): string {
  return `${strategy(strategyId)}/logs?${new URLSearchParams({ environment, supervisor_id: supervisorId, since, n: '200' })}`
}

/** EventSource can't set headers, so the login token goes in the query. */
export function eventsUrl(strategyId: string, environment: string, token: string | null): string {
  return `${strategy(strategyId)}/events?${new URLSearchParams({ environment, ...(token ? { token } : {}) })}`
}
