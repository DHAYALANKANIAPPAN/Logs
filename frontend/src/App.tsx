import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Activity, ArrowUpRight, Blocks, FlaskConical, LayoutDashboard, ListFilter, Server, Settings as SettingsIcon, ShieldCheck, X, Zap } from 'lucide-react'
import { api, mock, useApps, useHealth, useIncidents, useScenarios, useSettings, useStats } from './api'
import { IncidentDetail } from './IncidentDetail'
import { Badge, Meter, Panel, clock, duration, label } from './ui'
import type { Incident, Settings, Workload } from './types'

const navigation = [
  { id: 'overview', name: 'Overview', icon: LayoutDashboard },
  { id: 'incidents', name: 'Incidents', icon: Activity },
  { id: 'chaos', name: 'Chaos lab', icon: FlaskConical },
] as const
type Page = typeof navigation[number]['id']
const fromHash = (): Page => navigation.find(item => `#${item.id}` === window.location.hash)?.id ?? 'overview'
const statuses = ['detected', 'diagnosing', 'judging', 'awaiting_approval', 'healing', 'verifying', 'resolved', 'escalated', 'failed']

function WorkloadCard({ app, open }: { app: Workload; open: (id: string) => void }) {
  return <article className="workload">
    <div className="workload-heading"><div className="icon-box"><Server size={17}/></div><div><h3>{app.name}</h3><p>{app.namespace} <span>·</span> {app.platform === 'k8s' ? 'Kubernetes' : label(app.platform)}</p></div><Badge value={app.status}/></div>
    <div className="workload-pods"><span>Pods ready</span><strong>{app.pods.ready} / {app.pods.total}</strong></div>
    <Meter name="CPU" value={app.metrics.cpu_pct}/><Meter name="Memory" value={app.metrics.mem_pct}/>
    <div className="workload-foot"><span>{app.metrics.restarts_1h} restarts in 1h</span>{app.read_only ? <span>Read-only</span> : app.last_incident_id && <button className="link" onClick={() => open(app.last_incident_id!)}>Last incident <ArrowUpRight size={13}/></button>}</div>
  </article>
}

function Overview({ apps, incidents, open, go }: { apps: Workload[]; incidents: Incident[]; open: (id: string) => void; go: (page: Page) => void }) {
  const { data: stats } = useStats()
  const cards = [
    ['Apps healthy', stats ? `${stats.apps_healthy} / ${stats.apps_total}` : '—', 'Discovered workloads'],
    ['Open incidents', stats?.open_incidents ?? '—', 'Across all workloads'],
    ['Avg. time to heal', duration(stats?.avg_heal_seconds), 'Verified heals'],
    ['Resolved today', stats?.resolved_today ?? '—', `${stats?.escalated_today ?? 0} escalated`],
    ['AI diagnosed', stats ? `${Math.round(stats.ai_diagnosed_pct)}%` : '—', 'Share of diagnoses'],
  ]
  return <>
    <header className="page-title"><h1>Overview</h1><p>Workload health and incident activity across your cluster.</p></header>
    <div className="stats">{cards.map(([name, value, note]) => <article className="stat" key={name}><p>{name}</p><strong>{value}</strong><small>{note}</small></article>)}</div>
    <div className="overview-grid">
      <section><div className="section-line"><h2>Workloads</h2><span className="muted">{apps.length} discovered</span></div>
        {apps.length ? <div className="workloads">{apps.map(app => <WorkloadCard key={app.id} app={app} open={open}/>)}</div> : <p className="empty"><Blocks size={23}/>Waiting for telemetry from Kubernetes.</p>}
      </section>
      <Panel title="Live incidents" action={<button className="link" onClick={() => go('incidents')}>View all</button>}>
        {incidents.length ? <ul className="feed">{incidents.slice(0, 7).map(incident => <li key={incident.id}><button onClick={() => open(incident.id)}>
          <span className={`feed-dot tone-${incident.severity.toLowerCase()}`}/><span><strong>{label(incident.signal.rule_id)}</strong><small>{incident.namespace}/{incident.app} · {clock(incident.detected_at)}</small></span><Badge value={incident.status}/></button></li>)}</ul>
          : <div className="empty"><ShieldCheck size={23}/><p>No incidents yet.</p><button className="link" onClick={() => go('chaos')}>Open the chaos lab</button></div>}
      </Panel>
    </div>
  </>
}

function Incidents({ incidents, selected, open, go }: { incidents: Incident[]; selected: string | null; open: (id: string) => void; go: (page: Page) => void }) {
  const detail = useRef<HTMLDivElement>(null)
  const [status, setStatus] = useState('')
  const [severity, setSeverity] = useState('')
  const [app, setApp] = useState('')
  const appId = (incident: Incident) => `${incident.namespace}/${incident.app}`
  const filtered = incidents.filter(incident => (!status || incident.status === status) && (!severity || incident.severity === severity) && (!app || appId(incident) === app))
  const current = incidents.find(incident => incident.id === selected)
  const currentId = current?.id
  useEffect(() => {
    if (currentId && detail.current) {
      detail.current.focus({ preventScroll: true })
      detail.current.scrollIntoView({ block: 'start' })
    }
  }, [currentId])
  return <><header className="page-title"><h1>Incidents</h1><p>Inspect detection, safety decisions and healing outcomes.</p></header>
    <section className="panel table-panel">
      <div className="filters"><ListFilter size={18}/><label>Status<select value={status} onChange={event => setStatus(event.target.value)}><option value="">All statuses</option>{statuses.map(value => <option key={value} value={value}>{label(value)}</option>)}</select></label>
        <label>Severity<select value={severity} onChange={event => setSeverity(event.target.value)}><option value="">All severities</option>{['CRITICAL','HIGH','WARNING'].map(value => <option key={value} value={value}>{label(value.toLowerCase())}</option>)}</select></label>
        <label>Workload<select value={app} onChange={event => setApp(event.target.value)}><option value="">All workloads</option>{[...new Set(incidents.map(appId))].map(value => <option key={value}>{value}</option>)}</select></label></div>
      {filtered.length ? <div className="table-scroll"><table><thead><tr><th>Signal</th><th>Workload</th><th>Severity</th><th>Status</th><th>Detected</th></tr></thead><tbody>
        {filtered.map(incident => <tr key={incident.id} className={incident.id === selected ? 'selected' : ''}><td><button className="link" onClick={() => open(incident.id)}>{label(incident.signal.rule_id)}</button></td><td>{appId(incident)}</td><td><Badge value={incident.severity}/></td><td><Badge value={incident.status}/></td><td>{clock(incident.detected_at)}</td></tr>)}
      </tbody></table></div> : <div className="empty"><p>{incidents.length ? 'No incidents match these filters.' : 'No incidents yet.'}</p>{!incidents.length && <button className="link" onClick={() => go('chaos')}>Open the chaos lab</button>}</div>}
    </section>
    {current && <div ref={detail} tabIndex={-1} aria-label="Incident detail"><IncidentDetail key={current.id} incident={current}/></div>}
  </>
}

function Chaos({ apps }: { apps: Workload[] }) {
  const scenarios = useScenarios()
  const client = useQueryClient()
  const [confirm, setConfirm] = useState(false)
  const [message, setMessage] = useState('')
  const trigger = useMutation({
    mutationFn: (input: { scenario: string; target_app: string }) => api('/simulate', input),
    onSuccess: async () => { setMessage('Scenario triggered. Waiting for telemetry.'); await client.invalidateQueries() },
  })
  const reset = useMutation({
    mutationFn: () => api('/simulate/reset', {}),
    onSuccess: async () => { setConfirm(false); setMessage('Demo reset completed.'); await client.invalidateQueries() },
  })
  const error = trigger.error ?? reset.error ?? scenarios.error
  return <><header className="page-title with-action"><div><h1>Chaos lab</h1><p>Trigger controlled faults in the demo workloads.</p></div><button className="button" disabled={trigger.isPending || reset.isPending} onClick={() => { trigger.reset(); reset.reset(); setConfirm(true) }}>Reset demo</button></header>
    {confirm && <div className="confirmation panel" role="alert"><span>Restore the demo workloads and stop active scenarios?</span><button className="button" onClick={() => setConfirm(false)} disabled={reset.isPending}>Cancel</button><button className="button primary" disabled={reset.isPending} onClick={() => reset.mutate()}>{reset.isPending ? 'Resetting…' : 'Confirm reset'}</button></div>}
    {error && <p className="alert" role="alert">{error.message}</p>}
    {message && !error && <p className="notice" role="status">{message}</p>}
    {scenarios.isLoading && <p className="muted">Loading scenarios…</p>}
    <div className="scenario-grid">{scenarios.data?.map(scenario => {
      const workload = apps.find(app => app.id === scenario.target)
      const running = trigger.isPending && trigger.variables.scenario === scenario.id
      return <article className="panel scenario" key={scenario.id}><div className="scenario-heading"><div className="icon-box"><FlaskConical size={19}/></div><Badge value={workload?.status ?? 'pending'}>{workload ? label(workload.status) : 'Awaiting discovery'}</Badge></div>
        <h2>{scenario.label}</h2><p>{scenario.description}</p>
        <dl><div><dt>Target</dt><dd><code>{scenario.target}</code></dd></div><div><dt>Detection</dt><dd>{label(scenario.expected_detection)}</dd></div><div><dt>Expected action</dt><dd>{label(scenario.expected_action)}</dd></div></dl>
        <button className="button" disabled={trigger.isPending || reset.isPending || scenario.active} onClick={() => { setMessage(''); reset.reset(); trigger.mutate({ scenario: scenario.id, target_app: scenario.target }) }}><Zap size={15}/>{running ? 'Triggering…' : scenario.active ? 'Active' : 'Trigger'}</button></article>
    })}</div>
  </>
}

const preferences: { key: keyof Settings; name: string; detail: string }[] = [
  { key: 'autoheal_enabled', name: 'Auto-heal', detail: 'Automatically process detected incidents.' },
  { key: 'dry_run', name: 'Dry run', detail: 'Record planned actions without changing workloads.' },
  { key: 'require_approval', name: 'Require approval', detail: 'Wait for an operator before executing a fix.' },
  { key: 'llm_enabled', name: 'LLM diagnosis', detail: 'Use Groq for diagnosis and safety review when available.' },
]

export function App() {
  const [page, setPage] = useState<Page>(fromHash)
  const [selected, select] = useState<string | null>(null)
  const [drawer, setDrawer] = useState(false)
  const [toast, setToast] = useState<Incident | null>(null)
  const seen = useRef<Set<string> | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const health = useHealth()
  const preferencesQuery = useSettings()
  const apps = useApps()
  const incidents = useIncidents()
  const client = useQueryClient()
  const update = useMutation({ mutationFn: (value: Partial<Settings>) => api<Settings>('/settings', value), onSuccess: data => { client.setQueryData(['/settings'], data); void client.invalidateQueries({ queryKey: ['/stats'] }) } })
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
    if (!previous) { seen.current = new Set(incidents.data.map(incident => incident.id)); return }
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
  function go(next: Page) { setPage(next); window.location.hash = next; window.scrollTo(0, 0) }
  function open(id: string) { select(id); go('incidents') }
  const settings = preferencesQuery.data
  const error = health.error ?? apps.error ?? incidents.error ?? preferencesQuery.error ?? update.error
  return <>
    <header className="topbar"><div className="top-inner"><a className="wordmark" href="#overview" onClick={() => go('overview')}><span><Activity size={21}/></span>Autoheal</a>
      <div className="connections" aria-label="Service connections">{(['backend','prometheus','loki','groq','cluster'] as const).map(service => {
        const state = health.data?.[service] ?? (health.isError ? 'unreachable' : 'checking')
        return <span key={service} title={`${label(service)} · ${label(state)}`}><i className={`connection-${state}`}/>{service === 'groq' ? 'Groq' : label(service)}</span>
      })}</div>
      <div className="top-controls">{mock && <Badge value="pending">Mock data</Badge>}{settings?.dry_run && <Badge value="warning">Dry run</Badge>}
        <button className="toggle-label" role="switch" aria-checked={settings?.autoheal_enabled ?? false} disabled={!settings || update.isPending} onClick={() => update.mutate({ autoheal_enabled: !settings?.autoheal_enabled })}><span className="switch" data-on={settings?.autoheal_enabled}/><span>Auto-heal</span></button>
        <button className="icon-button" aria-label="Settings" onClick={() => setDrawer(true)}><SettingsIcon size={19}/></button>
      </div></div>
      <nav className="nav" aria-label="Main navigation">{navigation.map(({ id, name, icon: Icon }) => <a key={id} href={`#${id}`} aria-current={page === id ? 'page' : undefined} onClick={() => go(id)}><Icon size={16}/>{name}</a>)}</nav>
    </header>
    <main>{error && <p className="alert" role="alert">{error.message}</p>}
      {page === 'overview' && <Overview apps={apps.data ?? []} incidents={incidents.data ?? []} open={open} go={go}/>}
      {page === 'incidents' && <Incidents incidents={incidents.data ?? []} selected={selected} open={open} go={go}/>}
      {page === 'chaos' && <Chaos apps={apps.data ?? []}/>}
    </main>
    <dialog ref={dialog} className="settings-drawer" aria-labelledby="settings-heading" onClose={() => setDrawer(false)}>
      <div className="section-line"><h2 id="settings-heading">Settings</h2><button className="icon-button" aria-label="Close settings" onClick={() => setDrawer(false)}><X size={20}/></button></div>
      {preferences.map(item => <div className="preference" key={item.key}><div><strong id={item.key}>{item.name}</strong><p>{item.detail}</p></div><button className="switch" type="button" role="switch" aria-labelledby={item.key} aria-checked={settings?.[item.key] ?? false} data-on={settings?.[item.key]} disabled={!settings || update.isPending} onClick={() => update.mutate({ [item.key]: !settings?.[item.key] })}/></div>)}
      {update.error && <p className="alert" role="alert">{update.error.message}</p>}
    </dialog>
    {toast && <aside className="toast" role="status"><Activity size={18}/><div><strong>New incident</strong><button className="link" onClick={() => { open(toast.id); setToast(null) }}>{toast.app} · {label(toast.signal.rule_id)}</button></div><button className="icon-button" aria-label="Dismiss notification" onClick={() => setToast(null)}><X size={17}/></button></aside>}
  </>
}
