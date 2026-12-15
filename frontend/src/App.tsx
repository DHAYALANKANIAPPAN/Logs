import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  ArrowUpRight,
  Blocks,
  Box,
  Building2,
  Clipboard,
  LayoutDashboard,
  ListFilter,
  LogOut,
  Pause,
  Play,
  Plus,
  Server,
  Settings as SettingsIcon,
  Terminal,
  X,
} from 'lucide-react'
import {
  api,
  createWorkspace,
  getStoredToken,
  mock,
  setStoredToken,
  useApps,
  useHealth,
  useIncidents,
  useLogs,
  useSettings,
  useStats,
  useTenant,
} from './api'
import { AppDetail } from './AppDetail'
import { ConnectAppModal } from './ConnectAppModal'
import { IncidentDetail } from './IncidentDetail'
import { Badge, clock, duration, label, percent } from './ui'
import type { EnvType, Incident, LogEntry, Settings, Workload } from './types'

const navigation = [
  { id: 'overview', name: 'Overview', icon: LayoutDashboard },
  { id: 'apps', name: 'Apps', icon: Blocks },
  { id: 'incidents', name: 'Incidents', icon: Activity },
] as const
type Page = (typeof navigation)[number]['id']
const fromHash = (): Page => navigation.find(item => `#${item.id}` === window.location.hash)?.id ?? 'overview'
const statuses = ['detected', 'diagnosing', 'judging', 'awaiting_approval', 'healing', 'verifying', 'resolved', 'escalated', 'failed']

function envIcon(envType: EnvType) {
  if (envType === 'kubernetes') return Box
  if (envType === 'vm') return Terminal
  return Server
}

function WorkspaceGate({ onAuthenticated }: { onAuthenticated: () => void }) {
  const [mode, setMode] = useState<'create' | 'signin'>('create')
  const [name, setName] = useState('')
  const [tokenInput, setTokenInput] = useState('')
  const [createdToken, setCreatedToken] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const createMut = useMutation({
    mutationFn: (workspaceName: string) => createWorkspace(workspaceName),
    onSuccess: data => {
      setStoredToken(data.admin_token)
      setCreatedToken(data.admin_token)
      setErr(null)
    },
    onError: error => setErr(error.message),
  })

  const signInMut = useMutation({
    mutationFn: async (token: string) => {
      setStoredToken(token)
      try {
        return await api('/tenant')
      } catch (e) {
        setStoredToken(null)
        throw e
      }
    },
    onSuccess: () => {
      setErr(null)
      onAuthenticated()
    },
    onError: error => setErr(error.message),
  })

  async function copyToken() {
    if (!createdToken) return
    try {
      await navigator.clipboard.writeText(createdToken)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  return (
    <main className="gate-shell">
      <section className="panel gate-card">
        <div className="wordmark" style={{ marginBottom: 14 }}>
          <span><Activity size={21}/></span>
          Autoheal
        </div>
        {createdToken ? (
          <div className="stack">
            <h1>Workspace created</h1>
            <p className="notice">Copy your workspace admin token now. It is shown once and cannot be retrieved again.</p>
            <div className="section-line">
              <code className="token-box">{createdToken}</code>
              <button type="button" className="button subtle" onClick={copyToken}>
                <Clipboard size={14}/>{copied ? 'Copied' : 'Copy'}
              </button>
            </div>
            <button type="button" className="button primary" onClick={onAuthenticated}>
              Continue to dashboard
            </button>
          </div>
        ) : (
          <div className="stack">
            <div className="tab-row">
              <button type="button" className={`button subtle ${mode === 'create' ? 'primary' : ''}`} onClick={() => { setMode('create'); setErr(null) }}>
                Create workspace
              </button>
              <button type="button" className={`button subtle ${mode === 'signin' ? 'primary' : ''}`} onClick={() => { setMode('signin'); setErr(null) }}>
                Sign in with token
              </button>
            </div>
            {mode === 'create' ? (
              <form
                className="stack"
                onSubmit={e => {
                  e.preventDefault()
                  if (!name.trim()) return setErr('Workspace name is required.')
                  createMut.mutate(name.trim())
                }}
              >
                <h1>Create workspace</h1>
                <p className="muted">Isolate apps, telemetry, and healing policies in a dedicated workspace.</p>
                <label className="field">
                  <span>Workspace name</span>
                  <input value={name} onChange={e => setName(e.target.value)} placeholder="acme-prod" autoFocus/>
                </label>
                {err && <p className="alert" role="alert">{err}</p>}
                <button type="submit" className="button primary" disabled={createMut.isPending}>
                  {createMut.isPending ? 'Creating…' : 'Create workspace'}
                </button>
              </form>
            ) : (
              <form
                className="stack"
                onSubmit={e => {
                  e.preventDefault()
                  if (!tokenInput.trim()) return setErr('Admin token is required.')
                  signInMut.mutate(tokenInput.trim())
                }}
              >
                <h1>Sign in</h1>
                <p className="muted">Paste an existing workspace admin token.</p>
                <label className="field">
                  <span>Admin token</span>
                  <input type="password" value={tokenInput} onChange={e => setTokenInput(e.target.value)} placeholder="ah_..." autoFocus/>
                </label>
                {err && <p className="alert" role="alert">{err}</p>}
                <button type="submit" className="button primary" disabled={signInMut.isPending}>
                  {signInMut.isPending ? 'Verifying…' : 'Sign in'}
                </button>
              </form>
            )}
          </div>
        )}
      </section>
    </main>
  )
}

function InventoryRow({ app, openApp, openIncident }: { app: Workload; openApp: (id: string) => void; openIncident: (id: string) => void }) {
  const Icon = envIcon(app.env_type)
  const target = app.env_type === 'kubernetes'
    ? [app.target.namespace, app.target.workload].filter(Boolean).join('/')
    : String(app.target.container_name ?? app.target.unit ?? app.name)
  return (
    <tr>
      <td><button type="button" className="link" onClick={() => openApp(app.id)}><Icon size={14}/>{app.name}</button></td>
      <td className="inventory-target" title={target}><code>{target}</code></td>
      <td><Badge value={app.status}/></td>
      <td>{app.pods.ready}/{app.pods.total}</td>
      <td>{percent(app.metrics.cpu_pct)}</td>
      <td>{percent(app.metrics.mem_pct)}</td>
      <td>{app.last_incident_id && <button type="button" className="link" onClick={() => openIncident(app.last_incident_id!)} aria-label={`Last incident for ${app.name}`}><ArrowUpRight size={14}/></button>}</td>
    </tr>
  )
}

function Overview({
  apps,
  openIncident,
  openApp,
  onConnect,
}: {
  apps: Workload[]
  openIncident: (id: string) => void
  openApp: (id: string) => void
  onConnect: () => void
}) {
  const { data: stats } = useStats(true)
  const cards = [
    ['Apps healthy', stats ? `${stats.apps_healthy} / ${stats.apps_total}` : '—', 'Connected workloads'],
    ['Open incidents', stats?.open_incidents ?? '—', 'Across workspace'],
    ['Avg. time to heal', duration(stats?.avg_heal_seconds), 'Verified heals'],
    ['Resolved today', stats?.resolved_today ?? '—', `${stats?.escalated_today ?? 0} escalated`],
    ['AI diagnosed', stats ? `${Math.round(stats.ai_diagnosed_pct)}%` : '—', 'Share of diagnoses'],
  ]
  return (
    <>
      <header className="page-title with-action">
        <div>
          <h1>Overview</h1>
          <p>Workload health, Kubernetes queue telemetry, and incident automation across your workspace.</p>
        </div>
        <button type="button" className="button primary" onClick={onConnect}><Plus size={16}/>Connect app</button>
      </header>
      <div className="stats">
        {cards.map(([name, value, note]) => (
          <article className="stat" key={name}><p>{name}</p><strong>{value}</strong><small>{note}</small></article>
        ))}
      </div>
      <section className="panel inventory">
        <div className="section-line"><h2>Connected fleet</h2><span className="muted">{apps.length} connected</span></div>
        {apps.length ? (
          <div className="table-scroll">
            <table aria-label="Workload telemetry" className="inventory-telemetry">
              <thead><tr>{['App', 'Target', 'Status', 'Ready', 'CPU', 'Memory', 'Incident'].map(column => <th key={column} scope="col">{column}</th>)}</tr></thead>
              <tbody>{apps.map(app => <InventoryRow key={app.id} app={app} openApp={openApp} openIncident={openIncident}/>)}</tbody>
            </table>
          </div>
        ) : (
          <div className="empty">
            <Blocks size={23}/>
            <p>No apps connected yet. Connect your first app to start monitoring and self-healing.</p>
            <button type="button" className="button primary" onClick={onConnect}><Plus size={15}/>Connect app</button>
          </div>
        )}
      </section>
    </>
  )
}

function AppsPage({
  apps,
  incidents,
  selectedAppId,
  selectApp,
  onConnect,
  onOpenIncident,
}: {
  apps: Workload[]
  incidents: Incident[]
  selectedAppId: string | null
  selectApp: (id: string | null) => void
  onConnect: () => void
  onOpenIncident: (id: string) => void
}) {
  const current = apps.find(a => a.id === selectedAppId)
  if (current) {
    return (
      <AppDetail
        app={current}
        incidents={incidents}
        onBack={() => selectApp(null)}
        onOpenIncident={onOpenIncident}
      />
    )
  }

  return (
    <>
      <header className="page-title with-action">
        <div>
          <h1>Apps</h1>
          <p>Connected workloads across Kubernetes, Docker containers, and Linux servers.</p>
        </div>
        <button type="button" className="button primary" onClick={onConnect}><Plus size={16}/>Connect app</button>
      </header>
      {apps.length ? (
        <div className="workloads">
          {apps.map(app => {
            const Icon = envIcon(app.env_type)
            return (
              <article className="workload" key={app.id}>
                <div className="workload-heading">
                  <div className="icon-box"><Icon size={17}/></div>
                  <div>
                    <h3><button type="button" className="link" onClick={() => selectApp(app.id)}>{app.name}</button></h3>
                    <p>{label(app.env_type)} <span>·</span> {app.connector.host ?? 'Cluster'}</p>
                  </div>
                  <Badge value={app.status}/>
                </div>
                <dl className="facts" style={{ marginTop: 14 }}>
                  <div><dt>Logs</dt><dd>{app.connector.logs_flowing ? 'Flowing' : 'Waiting'}</dd></div>
                  <div><dt>Metrics</dt><dd>{app.connector.metrics_flowing ? 'Flowing' : 'Waiting'}</dd></div>
                  <div><dt>Last telemetry</dt><dd>{app.last_telemetry_at ? clock(app.last_telemetry_at) : '—'}</dd></div>
                </dl>
                <div className="workload-foot">
                  <span>{app.metrics.restarts_1h} restarts in 1h</span>
                  <button type="button" className="link" onClick={() => selectApp(app.id)}>Manage app</button>
                </div>
              </article>
            )
          })}
        </div>
      ) : (
        <div className="empty">
          <Blocks size={25}/>
          <p>No apps connected yet. Connect your first app to start monitoring and self-healing.</p>
          <button type="button" className="button primary" onClick={onConnect}><Plus size={16}/>Connect app</button>
        </div>
      )}
    </>
  )
}

function Incidents({
  incidents,
  selected,
  open,
  go,
}: {
  incidents: Incident[]
  selected: string | null
  open: (id: string) => void
  go: (page: Page) => void
}) {
  const detail = useRef<HTMLDivElement>(null)
  const [status, setStatus] = useState('')
  const [severity, setSeverity] = useState('')
  const [app, setApp] = useState('')
  const filtered = incidents.filter(
    incident => (!status || incident.status === status) && (!severity || incident.severity === severity) && (!app || incident.app === app),
  )
  const current = incidents.find(incident => incident.id === selected)
  const currentId = current?.id
  useEffect(() => {
    if (currentId && detail.current) {
      detail.current.focus({ preventScroll: true })
      detail.current.scrollIntoView({ block: 'start' })
    }
  }, [currentId])
  return (
    <>
      <header className="page-title"><h1>Incidents</h1><p>Inspect detection, safety decisions and healing outcomes.</p></header>
      <section className="panel table-panel">
        <div className="filters">
          <ListFilter size={18}/>
          <label>Status
            <select value={status} onChange={event => setStatus(event.target.value)}>
              <option value="">All statuses</option>
              {statuses.map(value => <option key={value} value={value}>{label(value)}</option>)}
            </select>
          </label>
          <label>Severity
            <select value={severity} onChange={event => setSeverity(event.target.value)}>
              <option value="">All severities</option>
              {['CRITICAL', 'HIGH', 'WARNING'].map(value => <option key={value} value={value}>{label(value.toLowerCase())}</option>)}
            </select>
          </label>
          <label>App
            <select value={app} onChange={event => setApp(event.target.value)}>
              <option value="">All apps</option>
              {[...new Set(incidents.map(inc => inc.app))].map(value => <option key={value}>{value}</option>)}
            </select>
          </label>
        </div>
        {filtered.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr><th>Signal</th><th>App</th><th>Environment</th><th>Executor</th><th>Severity</th><th>Status</th><th>Detected</th></tr>
              </thead>
              <tbody>
                {filtered.map(incident => (
                  <tr key={incident.id} className={incident.id === selected ? 'selected' : ''}>
                    <td>
                      <button type="button" className="link" onClick={() => open(incident.id)}>{label(incident.signal.rule_id)}</button>
                      {(incident.recurrence ?? 0) >= 2 && <> <Badge value="warning">{incident.recurrence}x</Badge></>}
                    </td>
                    <td>{incident.app}</td>
                    <td><Badge value={incident.env_type ?? 'kubernetes'}>{label(incident.env_type ?? 'kubernetes')}</Badge></td>
                    <td><code>{incident.executor ?? 'k8s'}</code></td>
                    <td><Badge value={incident.severity}/></td>
                    <td><Badge value={incident.status}/></td>
                    <td className="incident-time"><time dateTime={incident.detected_at}>{clock(incident.detected_at)}</time></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="empty">
            <p>{incidents.length ? 'No incidents match these filters.' : 'No incidents yet.'}</p>
            {!incidents.length && <button type="button" className="link" onClick={() => go('apps')}>Go to Apps</button>}
          </div>
        )}
      </section>
      {current && <div ref={detail} tabIndex={-1} aria-label="Incident detail"><IncidentDetail key={current.id} incident={current}/></div>}
    </>
  )
}

const preferences: { key: 'autoheal_enabled' | 'dry_run' | 'require_approval' | 'llm_enabled'; name: string; detail: string }[] = [
  { key: 'autoheal_enabled', name: 'Auto-heal', detail: 'Automatically process detected incidents.' },
  { key: 'dry_run', name: 'Dry run', detail: 'Record planned actions without changing workloads.' },
  { key: 'require_approval', name: 'Require approval', detail: 'Wait for an operator before executing a fix.' },
  { key: 'llm_enabled', name: 'LLM diagnosis', detail: 'Use Groq for diagnosis and safety review when available.' },
]

function LiveLogDock({
  apps,
  logs,
  selectedAppId,
  onSelectApp,
  paused,
  onTogglePause,
  isFetching,
}: {
  apps: Workload[]
  logs: LogEntry[]
  selectedAppId: string
  onSelectApp: (id: string) => void
  paused: boolean
  onTogglePause: () => void
  isFetching: boolean
}) {
  return (
    <section className="panel live-logs-dock" aria-label="Live telemetry logs">
      <div className="panel-heading">
        <div className="live-logs-title">
          <i className={`feed-dot ${paused ? 'feed-paused' : 'feed-live'}`}/>
          <h3>Live telemetry logs</h3>
        </div>
        <div className="live-logs-controls">
          <select
            aria-label="Filter logs by app"
            value={selectedAppId}
            onChange={e => onSelectApp(e.target.value)}
          >
            <option value="">All apps</option>
            {apps.map(app => (
              <option key={app.id} value={app.id}>{app.name}</option>
            ))}
          </select>
          <button
            type="button"
            className="icon-button"
            aria-label={paused ? 'Resume log stream' : 'Pause log stream'}
            title={paused ? 'Resume stream' : 'Pause stream'}
            onClick={onTogglePause}
          >
            {paused ? <Play size={14}/> : <Pause size={14}/>}
          </button>
        </div>
      </div>

      <div className="log-stream" role="log" aria-live="off">
        {logs.length ? logs.map((entry, idx) => {
          const isMq = entry.app.includes('mq') || /\bAMQ[0-9]{4}[IEWSC]\b/.test(entry.line)
          const isErr = /\b(ERROR|CRIT|FATAL|OOMKilled|AMQ[0-9]{4}E)\b/i.test(entry.line)
          const iso = new Date(entry.ts * 1000).toISOString()
          return (
            <div key={`${entry.ts}-${idx}`} className={`log-row ${isErr ? 'log-err' : isMq ? 'log-mq' : ''}`}>
              <time dateTime={iso}>{clock(iso)}</time>
              <span className="log-app">{entry.app}</span>
              <span className="log-text">{entry.line}</span>
            </div>
          )
        }) : (
          <div className="log-empty">
            {isFetching ? 'Polling Loki & IBM MQ streams…' : 'Waiting for cluster telemetry logs…'}
          </div>
        )}
      </div>
    </section>
  )
}

export function App() {
  const [authed, setAuthed] = useState(() => Boolean(getStoredToken()))
  const [page, setPage] = useState<Page>(fromHash)
  const [selectedIncident, selectIncident] = useState<string | null>(null)
  const [selectedApp, selectApp] = useState<string | null>(null)
  const [connectOpen, setConnectOpen] = useState(false)
  const [drawer, setDrawer] = useState(false)
  const [webhookInput, setWebhookInput] = useState('')
  const [toast, setToast] = useState<Incident | null>(null)
  const seen = useRef<Set<string> | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)

  const [logAppFilter, setLogAppFilter] = useState('')
  const [logsPaused, setLogsPaused] = useState(false)

  const health = useHealth()
  const tenantQuery = useTenant(authed)
  const preferencesQuery = useSettings(authed)
  const apps = useApps(authed)
  const incidents = useIncidents(authed)
  const logsQuery = useLogs(authed && !logsPaused, logAppFilter)
  const client = useQueryClient()

  useEffect(() => {
    if (preferencesQuery.data) {
      setWebhookInput(preferencesQuery.data.webhook_url ?? '')
    }
  }, [preferencesQuery.data])

  useEffect(() => {
    if (tenantQuery.isError && !getStoredToken()) {
      setAuthed(false)
    }
  }, [tenantQuery.isError])

  const update = useMutation({
    mutationFn: (value: Partial<Settings>) => api<Settings>('/settings', { method: 'POST', body: value }),
    onSuccess: data => {
      client.setQueryData(['/settings'], data)
      void client.invalidateQueries({ queryKey: ['/stats'] })
    },
  })

  useEffect(() => {
    const onHash = () => setPage(fromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    if (drawer && !dialog.current?.open) dialog.current?.showModal()
    if (!drawer && dialog.current?.open) dialog.current.close()
  }, [drawer])

  useEffect(() => {
    if (!incidents.data) return
    const previous = seen.current
    if (!previous) {
      seen.current = new Set(incidents.data.map(incident => incident.id))
      return
    }
    const newest = incidents.data.find(incident => !previous.has(incident.id))
    incidents.data.forEach(incident => previous.add(incident.id))
    if (!newest) return
    setToast(newest)
  }, [incidents.data])

  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast(null), 7000)
    return () => window.clearTimeout(timer)
  }, [toast])

  function go(next: Page) {
    setPage(next)
    window.location.hash = next
    window.scrollTo(0, 0)
  }

  function openIncident(id: string) {
    selectIncident(id)
    go('incidents')
  }

  function openApp(id: string) {
    selectApp(id)
    go('apps')
  }

  function signOut() {
    setStoredToken(null)
    seen.current = null
    client.clear()
    setAuthed(false)
  }

  const settings = preferencesQuery.data
  const error = health.error ?? (authed ? (apps.error ?? incidents.error ?? preferencesQuery.error ?? update.error) : null)
  const recentIncidents = (incidents.data ?? []).slice(0, 6)
  const fleetApps = apps.data ?? []

  return (
    <>
      <header className="topbar">
        <div className="top-inner">
          <div className="brand-left">
            <a className="chimera-brand" href="#overview" onClick={() => go('overview')} title="Chimera Technologies · Autoheal Console">
              <img src="/chimera-logo.png" alt="Chimera — Built on Trust, Building Tech" className="chimera-logo-img"/>
              <span className="chimera-subtitle">Autoheal Console</span>
            </a>
          </div>

          <div className="connections" aria-label="Service connections">
            {(['backend', 'prometheus', 'loki', 'groq', 'cluster'] as const).map(service => {
              const state = health.data?.[service] ?? (health.isError ? 'unreachable' : 'checking')
              return (
                <span key={service} title={`${label(service)} · ${label(state)}`}>
                  <i className={`connection-${state}`}/>{service === 'groq' ? 'Groq' : label(service)}
                </span>
              )
            })}
          </div>

          {authed && (
            <div className="top-controls">
              {mock && <Badge value="pending">Mock data</Badge>}
              {settings?.dry_run && <Badge value="warning">Dry run</Badge>}
              <button
                type="button"
                className="toggle-label"
                role="switch"
                aria-checked={settings?.autoheal_enabled ?? false}
                disabled={!settings || update.isPending}
                onClick={() => update.mutate({ autoheal_enabled: !settings?.autoheal_enabled })}
              >
                <span className="switch" data-on={settings?.autoheal_enabled}/>
                <span>Auto-heal</span>
              </button>
              <button type="button" className="icon-button" aria-label="Settings" onClick={() => setDrawer(true)}>
                <SettingsIcon size={18}/>
              </button>
              <button type="button" className="icon-button" aria-label="Sign out" onClick={signOut}>
                <LogOut size={17}/>
              </button>
              {tenantQuery.data && (
                <div className="client-brand" title={`Client Workspace: ${tenantQuery.data.name}`}>
                  <span className="client-crest" aria-hidden="true"><Building2 size={15}/></span>
                  <div>
                    <small>CLIENT</small>
                    <strong className="workspace-name">{tenantQuery.data.name}</strong>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </header>

      {!authed ? (
        <WorkspaceGate onAuthenticated={() => { setAuthed(true); void client.invalidateQueries() }}/>
      ) : (
        <div className="palantir-shell">
          <aside className="left-rail">
            <nav className="rail-nav" aria-label="Main navigation">
              <div className="rail-label">Workspace</div>
              {navigation.map(({ id, name, icon: Icon }) => (
                <a
                  key={id}
                  href={`#${id}`}
                  aria-current={page === id ? 'page' : undefined}
                  onClick={() => { if (id === 'apps') selectApp(null); go(id) }}
                >
                  <Icon size={15}/>{name}
                </a>
              ))}
            </nav>

            <div className="rail-section">
              <div className="rail-label">
                <span>Monitored Fleet</span>
                <span>{fleetApps.length}</span>
              </div>
              <ul className="rail-fleet">
                {fleetApps.map(app => (
                  <li key={app.id}>
                    <button type="button" className="rail-app-btn" onClick={() => openApp(app.id)}>
                      <i className={`feed-dot feed-${app.status}`}/>
                      <span className="rail-app-name">{app.name}</span>
                      <small>{app.env_type === 'kubernetes' ? 'k8s' : app.env_type}</small>
                    </button>
                  </li>
                ))}
                {!fleetApps.length && <li className="muted" style={{ fontSize: '.78rem' }}>No workloads yet</li>}
              </ul>
              <button type="button" className="button primary subtle" style={{ width: '100%', marginTop: 10 }} onClick={() => setConnectOpen(true)}>
                <Plus size={14}/>Add workload
              </button>
            </div>
          </aside>

          <main className="center-pane">
            {error && <p className="alert" role="alert">{error.message}</p>}
            {page === 'overview' && (
              <Overview
                apps={fleetApps}
                openIncident={openIncident}
                openApp={openApp}
                onConnect={() => setConnectOpen(true)}
              />
            )}
            {page === 'apps' && (
              <AppsPage
                apps={fleetApps}
                incidents={incidents.data ?? []}
                selectedAppId={selectedApp}
                selectApp={selectApp}
                onConnect={() => setConnectOpen(true)}
                onOpenIncident={openIncident}
              />
            )}
            {page === 'incidents' && (
              <Incidents incidents={incidents.data ?? []} selected={selectedIncident} open={openIncident} go={go}/>
            )}
          </main>

          <aside className="right-pane" aria-label="Live operations stream">
            <section className="panel right-incidents-pane">
              <div className="panel-heading">
                <h3>Live incidents</h3>
                <button type="button" className="link" onClick={() => go('incidents')}>View all</button>
              </div>
              {recentIncidents.length ? (
                <ul className="live-feed">
                  {recentIncidents.map(incident => (
                    <li key={incident.id}>
                      <button type="button" className="live-feed-item" onClick={() => openIncident(incident.id)}>
                        <div className="live-feed-top">
                          <span className="live-feed-rule">{label(incident.signal.rule_id)}</span>
                          <Badge value={incident.status}/>
                        </div>
                        <div className="live-feed-meta">
                          <span>{incident.app}</span>
                          <time dateTime={incident.detected_at}>{clock(incident.detected_at)}</time>
                        </div>
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="muted" style={{ fontSize: '.82rem' }}>All monitored workloads are nominal.</p>
              )}
            </section>

            <LiveLogDock
              apps={fleetApps}
              logs={logsQuery.data ?? []}
              selectedAppId={logAppFilter}
              onSelectApp={setLogAppFilter}
              paused={logsPaused}
              onTogglePause={() => setLogsPaused(value => !value)}
              isFetching={logsQuery.isFetching}
            />
          </aside>
        </div>
      )}

      {connectOpen && (
        <ConnectAppModal
          onClose={() => setConnectOpen(false)}
          onOpenApp={appId => { setConnectOpen(false); openApp(appId) }}
        />
      )}

      <dialog ref={dialog} className="settings-drawer" aria-labelledby="settings-heading" onClose={() => setDrawer(false)}>
        <div className="section-line">
          <h2 id="settings-heading">Settings</h2>
          <button type="button" className="icon-button" aria-label="Close settings" onClick={() => setDrawer(false)}>
            <X size={20}/>
          </button>
        </div>
        {preferences.map(item => (
          <div className="preference" key={item.key}>
            <div>
              <strong id={item.key}>{item.name}</strong>
              <p>{item.detail}</p>
            </div>
            <button
              className="switch"
              type="button"
              role="switch"
              aria-labelledby={item.key}
              aria-checked={settings?.[item.key] ?? false}
              data-on={settings?.[item.key]}
              disabled={!settings || update.isPending}
              onClick={() => update.mutate({ [item.key]: !settings?.[item.key] })}
            />
          </div>
        ))}
        <form
          className="stack"
          style={{ marginTop: 16 }}
          onSubmit={e => {
            e.preventDefault()
            update.mutate({ webhook_url: webhookInput.trim() || '' })
          }}
        >
          <label className="field">
            <span>Alert webhook URL</span>
            <input value={webhookInput} onChange={e => setWebhookInput(e.target.value)} placeholder="https://hooks.example/autoheal"/>
          </label>
          <button type="submit" className="button" disabled={update.isPending}>Save webhook</button>
        </form>
        <p className="muted" style={{ marginTop: 16 }}>
          Workspace admin tokens are shown once when created. Individual app ingest tokens can be rotated from App detail.
        </p>
        {update.error && <p className="alert" role="alert">{update.error.message}</p>}
      </dialog>

      {toast && (
        <aside className="toast" role="status">
          <Activity size={18}/>
          <div>
            <strong>New incident</strong>
            <button type="button" className="link" onClick={() => { openIncident(toast.id); setToast(null) }}>
              {toast.app} · {label(toast.signal.rule_id)}
            </button>
          </div>
          <button type="button" className="icon-button" aria-label="Dismiss notification" onClick={() => setToast(null)}>
            <X size={17}/>
          </button>
        </aside>
      )}
    </>
  )
}
