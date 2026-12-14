import { useQuery } from '@tanstack/react-query'
import apps from './mock/apps.json'
import incidents from './mock/incidents.json'
import scenarios from './mock/scenarios.json'
import type { Health, Incident, Scenario, Settings, Stats, Workload } from './types'

const base = import.meta.env.VITE_API_URL || 'http://localhost:8000/api/v1'
export const mock = import.meta.env.VITE_USE_MOCK === 'true'
let settings: Settings = { autoheal_enabled: true, dry_run: false, require_approval: false, llm_enabled: true }
let activeScenario: string | null = null

export async function api<T>(path: string, payload?: unknown): Promise<T> {
  if (mock) {
    if (path === '/settings' && payload) settings = { ...settings, ...payload as Partial<Settings> }
    if (path === '/simulate' && payload) activeScenario = (payload as { scenario: string }).scenario
    if (path === '/simulate/reset') activeScenario = null
    const responses: Record<string, unknown> = {
      '/health': { backend: 'ok', prometheus: 'ok', loki: 'ok', groq: 'ok', cluster: 'ok' },
      '/apps': apps,
      '/stats': { apps_total: 2, apps_healthy: 1, open_incidents: 0, resolved_today: 1, avg_heal_seconds: 23, autoheal_enabled: settings.autoheal_enabled, ai_diagnosed_pct: 100, escalated_today: 0 },
      '/settings': settings,
      '/incidents': incidents,
      '/simulate/scenarios': scenarios.map(item => ({ ...item, active: item.id === activeScenario })),
    }
    return (path.startsWith('/incidents/') ? incidents[0] : responses[path] ?? { accepted: true }) as T
  }
  let response: Response
  try {
    response = await fetch(base + path, payload !== undefined ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) } : undefined)
  } catch {
    throw new Error(`Backend unreachable at ${base}. Start it with make backend.`)
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = typeof body?.detail === 'string' ? body.detail : response.statusText
    throw new Error(detail || `Request failed (${response.status}).`)
  }
  return await response.json() as T
}

function usePolling<T>(path: string) {
  return useQuery({ queryKey: [path], queryFn: () => api<T>(path), refetchInterval: 3000, retry: 1 })
}
export const useHealth = () => usePolling<Health>('/health')
export const useSettings = () => usePolling<Settings>('/settings')
export const useApps = () => usePolling<Workload[]>('/apps')
export const useStats = () => usePolling<Stats>('/stats')
export const useIncidents = () => usePolling<Incident[]>('/incidents')
export const useScenarios = () => usePolling<Scenario[]>('/simulate/scenarios')
