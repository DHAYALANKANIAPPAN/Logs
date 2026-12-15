import { useQuery } from '@tanstack/react-query'
import initialApps from './mock/apps.json'
import incidents from './mock/incidents.json'
import type {
  AppRegister,
  AppRegistered,
  EnvType,
  Health,
  Incident,
  LogEntry,
  OnboardingBundle,
  Settings,
  Stats,
  Tenant,
  TenantCreated,
  Workload,
} from './types'

const rootBase = (import.meta.env.VITE_API_URL || 'http://localhost:8000').replace(/\/api\/v1\/?$/, '')
const apiBase = `${rootBase}/api/v1`
const isMock = () => import.meta.env.VITE_USE_MOCK === 'true'
export const mock = isMock()
export const TOKEN_KEY = 'autoheal_admin_token'

export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}

export function setStoredToken(token: string | null) {
  if (token) localStorage.setItem(TOKEN_KEY, token)
  else localStorage.removeItem(TOKEN_KEY)
}

let mockSettings: Settings = {
  autoheal_enabled: true,
  dry_run: false,
  require_approval: false,
  llm_enabled: true,
  webhook_url: null,
}
let mockTenant: Tenant = {
  id: 'ten-mock',
  name: 'acme-prod',
  settings: mockSettings,
  created_at: '2026-12-14T10:00:00Z',
}
let mockApps: Workload[] = (initialApps as Workload[]).map(item => ({ ...item }))

function mockOnboarding(env: EnvType, name: string, target: Record<string, unknown>, token: string): OnboardingBundle {
  if (env === 'kubernetes') {
    const ns = String(target.namespace ?? 'demo')
    const wl = String(target.workload ?? name)
    return {
      token_shown_once: true,
      summary: `Managed-cluster monitoring enabled for Kubernetes Deployment ${ns}/${wl}.`,
      command: `kubectl get deploy -n ${ns} ${wl}`,
      files: [],
      notes: ['Uses existing cluster Promtail and Prometheus telemetry.', 'In-cluster Helm chart for external clusters is on the roadmap.'],
    }
  }
  if (env === 'docker') {
    const container = String(target.container_name ?? name)
    return {
      token_shown_once: true,
      summary: `Run this Compose stack on the Docker host running ${container}.`,
      command: 'docker compose -f autoheal-connector.yml up -d',
      files: [
        {
          path: 'autoheal-connector.yml',
          language: 'yaml',
          content: `services:\n  autoheal-agent:\n    image: autoheal/agent:dev\n    environment:\n      AUTOHEAL_TOKEN: "${token}"\n      AUTOHEAL_TARGET_CONTAINER: "${container}"\n`,
        },
        {
          path: 'promtail-config.yml',
          language: 'yaml',
          content: `clients:\n  - url: http://host.docker.internal:8000/ingest/v1/loki/push\n    bearer_token: "${token}"\n`,
        },
      ],
      notes: [`Mounts /var/run/docker.sock so Autoheal can restart or resize ${container} only.`, 'Outbound HTTP/HTTPS only.'],
    }
  }
  const unit = String(target.unit ?? `${name}.service`)
  return {
    token_shown_once: true,
    summary: `Run this installer on the Linux host running systemd unit ${unit}.`,
    command: 'sudo bash install-autoheal-connector.sh',
    files: [
      {
        path: 'install-autoheal-connector.sh',
        language: 'bash',
        content: `#!/usr/bin/env bash\n# Autoheal VM connector for ${unit}\nTOKEN='${token}'\n`,
      },
    ],
    notes: [`Installs promtail, prometheus agent, and autoheal-agent for ${unit}.`, 'Outbound HTTP/HTTPS only.'],
  }
}

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

export async function api<T>(
  path: string,
  options?: { method?: 'GET' | 'POST' | 'DELETE'; body?: unknown; auth?: boolean },
): Promise<T> {
  const method = options?.method ?? (options?.body !== undefined ? 'POST' : 'GET')
  const useAuth = options?.auth ?? path !== '/health'

  if (isMock()) {
    if (path === '/health') {
      return { backend: 'ok', prometheus: 'ok', loki: 'ok', groq: 'ok', cluster: 'ok' } as T
    }
    if (path === '/tenants' && method === 'POST') {
      const payload = options?.body as { name: string }
      mockTenant = { ...mockTenant, name: payload.name }
      return { tenant: mockTenant, admin_token: 'ah_mock0001_workspace_secret' } as T
    }
    if (path === '/tenant' && method === 'GET') {
      return { ...mockTenant, settings: mockSettings } as T
    }
    if (path === '/settings') {
      if (method === 'POST' && options?.body) {
        mockSettings = { ...mockSettings, ...(options.body as Partial<Settings>) }
        mockTenant = { ...mockTenant, settings: mockSettings }
      }
      return mockSettings as T
    }
    if (path === '/apps' && method === 'GET') return mockApps as T
    if (path === '/apps' && method === 'POST') {
      const req = options?.body as AppRegister
      const newApp: Workload = {
        id: `app-${Date.now()}`,
        tenant_id: mockTenant.id,
        name: req.name,
        env_type: req.env_type,
        target: req.target,
        metrics_config: req.metrics ?? null,
        status: 'connected',
        connector: {
          last_seen: req.env_type === 'kubernetes' ? null : new Date().toISOString(),
          version: req.env_type === 'kubernetes' ? null : '0.2.0',
          host: req.env_type === 'kubernetes' ? null : 'mock-host',
          logs_flowing: true,
          metrics_flowing: true,
        },
        pods: { ready: 1, total: 1 },
        metrics: { cpu_pct: 5, mem_pct: 28, restarts_1h: 0, error_rate_per_min: 0 },
        last_incident_id: null,
        created_at: new Date().toISOString(),
        last_telemetry_at: new Date().toISOString(),
      }
      mockApps = [newApp, ...mockApps]
      return {
        app: newApp,
        onboarding: mockOnboarding(req.env_type, req.name, req.target, 'ah_mock0002_ingest_secret'),
      } as AppRegistered as T
    }
    if (path.startsWith('/apps/') && path.endsWith('/rotate-token') && method === 'POST') {
      const id = path.split('/')[2]
      const found = mockApps.find(a => a.id === id)
      if (!found) throw new ApiError('App not found.', 404)
      return {
        app: found,
        onboarding: mockOnboarding(found.env_type, found.name, found.target, 'ah_mock0003_rotated_secret'),
      } as T
    }
    if (path.startsWith('/apps/') && method === 'GET') {
      const id = path.split('/')[2]
      const found = mockApps.find(a => a.id === id)
      if (!found) throw new ApiError('App not found.', 404)
      return found as T
    }
    if (path.startsWith('/apps/') && method === 'DELETE') {
      const id = path.split('/')[2]
      mockApps = mockApps.filter(a => a.id !== id)
      return { accepted: true, detail: 'App removed.' } as T
    }
    if (path === '/incidents') return incidents as T
    if (path.startsWith('/incidents/')) return (incidents as unknown as Incident[])[0] as T
    if (path === '/stats') {
      return {
        apps_total: mockApps.length,
        apps_healthy: mockApps.filter(a => a.status === 'healthy' || a.status === 'connected').length,
        open_incidents: 0,
        resolved_today: 2,
        avg_heal_seconds: 24.5,
        autoheal_enabled: mockSettings.autoheal_enabled,
        ai_diagnosed_pct: 100,
        escalated_today: 0,
      } as Stats as T
    }
    if (path.startsWith('/logs')) {
      const nowTs = Date.now() / 1000
      return [
        { ts: nowTs - 1, app_id: 'app-mq', app: 'ibm-mq', source: 'ibm-mq', line: 'AMQ5026I: Listener TCP listener QM1 started on port 1414.' },
        { ts: nowTs - 4, app_id: 'app-pharma', app: 'pharma-catalog', source: 'catalog', line: '{"event":"http_request","route":"/api/catalog","status":200}' },
      ] as T
    }
    return { accepted: true } as T
  }

  const url = path === '/health' ? `${rootBase}/health` : `${apiBase}${path}`
  const headers: Record<string, string> = {}
  if (options?.body !== undefined) headers['Content-Type'] = 'application/json'
  if (useAuth) {
    const token = getStoredToken()
    if (token) headers.Authorization = `Bearer ${token}`
  }

  let response: Response
  try {
    response = await fetch(url, {
      method,
      headers,
      body: options?.body !== undefined ? JSON.stringify(options.body) : undefined,
    })
  } catch {
    throw new ApiError(`Backend unreachable at ${rootBase}. Start it with make backend.`, 0)
  }

  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = typeof body?.detail === 'string' ? body.detail : response.statusText
    if (response.status === 401 && useAuth) {
      setStoredToken(null)
    }
    throw new ApiError(detail || `Request failed (${response.status}).`, response.status)
  }
  return (await response.json()) as T
}

function usePolling<T>(path: string, enabled = true, interval = 3000) {
  return useQuery({
    queryKey: [path],
    queryFn: () => api<T>(path),
    enabled,
    refetchInterval: interval,
    retry: 1,
  })
}

export const useHealth = () => usePolling<Health>('/health', true)
export const useTenant = (enabled: boolean) => usePolling<Tenant>('/tenant', enabled)
export const useSettings = (enabled: boolean) => usePolling<Settings>('/settings', enabled)
export const useApps = (enabled: boolean) => usePolling<Workload[]>('/apps', enabled)
export const useStats = (enabled: boolean) => usePolling<Stats>('/stats', enabled)
export const useIncidents = (enabled: boolean) => usePolling<Incident[]>('/incidents', enabled)
export const useLogs = (enabled: boolean, appId = '') => {
  const qs = appId ? `?app_id=${encodeURIComponent(appId)}&limit=80` : '?limit=80'
  return usePolling<LogEntry[]>(`/logs${qs}`, enabled, 3500)
}

export function createWorkspace(name: string) {
  return api<TenantCreated>('/tenants', { method: 'POST', body: { name }, auth: false })
}
