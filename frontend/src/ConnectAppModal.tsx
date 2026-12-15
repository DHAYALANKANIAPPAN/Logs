import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Box, Check, Clipboard, RefreshCw, Server, Terminal, X } from 'lucide-react'
import { api } from './api'
import { Indicator, label } from './ui'
import type { AppRegister, AppRegistered, EnvType, OnboardingBundle, Workload } from './types'

const SAFE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/
const SCRAPE_RE = /^[A-Za-z0-9_.-]+:[0-9]{1,5}$/

function validateId(value: string, field: string): string | null {
  if (!value.trim()) return `${field} is required.`
  if (value.includes('..') || !SAFE_ID_RE.test(value.trim())) {
    return `${field} must start with a letter or number and use only letters, numbers, ".", "_", or "-" (max 63 chars).`
  }
  return null
}

const envCards: { id: EnvType; title: string; detail: string; icon: typeof Server }[] = [
  { id: 'kubernetes', title: 'Kubernetes', detail: 'Existing Deployment observed from cluster telemetry.', icon: Box },
  { id: 'docker', title: 'Docker container', detail: 'Standalone container monitored by an outbound Compose connector.', icon: Server },
  { id: 'vm', title: 'Linux server', detail: 'Systemd service monitored by journald, Prometheus agent, and local agent.', icon: Terminal },
]

export function ConnectAppModal({
  onClose,
  onOpenApp,
}: {
  onClose: () => void
  onOpenApp: (appId: string) => void
}) {
  const client = useQueryClient()
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [name, setName] = useState('')
  const [envType, setEnvType] = useState<EnvType>('docker')
  const [namespace, setNamespace] = useState('demo')
  const [workload, setWorkload] = useState('')
  const [containerName, setContainerName] = useState('')
  const [unit, setUnit] = useState('')
  const [logPaths, setLogPaths] = useState('')
  const [exposeMetrics, setExposeMetrics] = useState(false)
  const [scrapeTarget, setScrapeTarget] = useState('host.docker.internal:8080')
  const [metricsPath, setMetricsPath] = useState('/metrics')
  const [validationError, setValidationError] = useState<string | null>(null)
  const [bundle, setBundle] = useState<OnboardingBundle | null>(null)
  const [createdAppId, setCreatedAppId] = useState<string | null>(null)
  const [activeFile, setActiveFile] = useState(0)
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [waitingSince, setWaitingSince] = useState<number | null>(null)
  const [timedOut, setTimedOut] = useState(false)

  const register = useMutation({
    mutationFn: (payload: AppRegister) => api<AppRegistered>('/apps', { method: 'POST', body: payload }),
    onSuccess: async data => {
      setCreatedAppId(data.app.id)
      setBundle(data.onboarding)
      setActiveFile(0)
      setStep(2)
      await client.invalidateQueries({ queryKey: ['/apps'] })
    },
  })

  const rotate = useMutation({
    mutationFn: (appId: string) => api<AppRegistered>(`/apps/${appId}/rotate-token`, { method: 'POST', body: {} }),
    onSuccess: data => {
      setBundle(data.onboarding)
      setActiveFile(0)
      setTimedOut(false)
      setWaitingSince(null)
      setStep(2)
    },
  })

  const appPoll = useQuery({
    queryKey: ['/apps', createdAppId],
    queryFn: () => api<Workload>(`/apps/${createdAppId}`),
    enabled: step === 3 && createdAppId !== null,
    refetchInterval: 2000,
  })

  useEffect(() => {
    if (step !== 3) return
    if (waitingSince === null) setWaitingSince(Date.now())
    const timer = window.setInterval(() => {
      if (waitingSince !== null && Date.now() - waitingSince >= 90000) {
        setTimedOut(true)
      }
    }, 1000)
    return () => window.clearInterval(timer)
  }, [step, waitingSince])

  const liveApp = appPoll.data
  const heartbeatDone = envType === 'kubernetes' ? true : Boolean(liveApp?.connector?.last_seen)
  const logsDone = Boolean(liveApp?.connector?.logs_flowing)
  const metricsDone = Boolean(liveApp?.connector?.metrics_flowing)
  const isConnected = Boolean(liveApp && liveApp.status !== 'pending_telemetry' && (logsDone || metricsDone))

  useEffect(() => {
    if (isConnected) {
      void client.invalidateQueries({ queryKey: ['/apps'] })
      void client.invalidateQueries({ queryKey: ['/stats'] })
    }
  }, [isConnected, client])

  async function copyText(key: string, text: string) {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedKey(key)
    } catch {
      setCopiedKey(null)
    }
  }

  function submitDetails(event: React.FormEvent) {
    event.preventDefault()
    const nameErr = validateId(name, 'App name')
    if (nameErr) return setValidationError(nameErr)

    let target: Record<string, unknown>
    if (envType === 'kubernetes') {
      const nsErr = validateId(namespace, 'Namespace')
      if (nsErr) return setValidationError(nsErr)
      const wlErr = validateId(workload, 'Workload')
      if (wlErr) return setValidationError(wlErr)
      target = { namespace: namespace.trim(), workload: workload.trim(), kind: 'Deployment' }
    } else if (envType === 'docker') {
      const cErr = validateId(containerName, 'Container name')
      if (cErr) return setValidationError(cErr)
      target = { container_name: containerName.trim() }
    } else {
      const uErr = validateId(unit, 'Systemd unit')
      if (uErr) return setValidationError(uErr)
      const paths = logPaths.split(/[\n,]+/).map(s => s.trim()).filter(Boolean)
      for (const p of paths) {
        if (!p.startsWith('/') || p.includes('..') || /\s/.test(p)) {
          return setValidationError('Log paths must be absolute paths without ".." or spaces.')
        }
      }
      target = { unit: unit.trim(), log_paths: paths }
    }

    let metrics: AppRegister['metrics'] = null
    if (exposeMetrics && envType !== 'kubernetes') {
      if (!SCRAPE_RE.test(scrapeTarget.trim())) {
        return setValidationError('Scrape target must be in host:port format.')
      }
      if (!metricsPath.trim().startsWith('/') || metricsPath.includes('..')) {
        return setValidationError('Metrics path must start with "/".')
      }
      metrics = { scrape_target: scrapeTarget.trim(), path: metricsPath.trim() }
    }

    setValidationError(null)
    register.mutate({ name: name.trim(), env_type: envType, target, metrics })
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget) onClose() }}>
      <section className="modal panel" role="dialog" aria-modal="true" aria-labelledby="connect-app-heading">
        <div className="section-line">
          <div>
            <h2 id="connect-app-heading">Connect app</h2>

          </div>
          <button className="icon-button" aria-label="Close connect app" onClick={onClose}><X size={18}/></button>
        </div>

        <ol className="wizard-steps" aria-label="Onboarding steps">
          <li className={step === 1 ? 'active' : 'done'} aria-current={step === 1 ? 'step' : undefined}>Details</li>
          <li className={step === 2 ? 'active' : step > 2 ? 'done' : ''} aria-current={step === 2 ? 'step' : undefined}>Install</li>
          <li className={step === 3 ? 'active' : ''} aria-current={step === 3 ? 'step' : undefined}>Verify connection</li>
        </ol>

        {step === 1 && (
          <form className="stack" onSubmit={submitDetails}>
            <label className="field">
              <span>App name</span>
              <input value={name} onChange={e => setName(e.target.value)} placeholder="payments-api" autoFocus/>
            </label>

            <div className="field">
              <span>Environment</span>
              <div className="env-cards">
                {envCards.map(card => {
                  const Icon = card.icon
                  return (
                    <button
                      type="button"
                      key={card.id}
                      className={`env-card ${envType === card.id ? 'selected' : ''}`}
                      onClick={() => setEnvType(card.id)}
                    >
                      <div className="icon-box"><Icon size={17}/></div>
                      <strong>{card.title}</strong>
                      <small>{card.detail}</small>
                    </button>
                  )
                })}
              </div>
            </div>

            {envType === 'kubernetes' && (
              <div className="field-row">
                <label className="field">
                  <span>Namespace</span>
                  <input value={namespace} onChange={e => setNamespace(e.target.value)} placeholder="demo"/>
                </label>
                <label className="field">
                  <span>Deployment workload</span>
                  <input value={workload} onChange={e => setWorkload(e.target.value)} placeholder="podinfo"/>
                </label>
              </div>
            )}

            {envType === 'docker' && (
              <label className="field">
                <span>Container name</span>
                <input value={containerName} onChange={e => setContainerName(e.target.value)} placeholder="payments-api"/>
              </label>
            )}

            {envType === 'vm' && (
              <>
                <label className="field">
                  <span>Systemd unit</span>
                  <input value={unit} onChange={e => setUnit(e.target.value)} placeholder="payments-api.service"/>
                </label>
                <label className="field">
                  <span>Optional log paths (comma-separated)</span>
                  <input value={logPaths} onChange={e => setLogPaths(e.target.value)} placeholder="/var/log/payments-api.log"/>
                </label>
              </>
            )}

            {envType !== 'kubernetes' && (
              <div className="stack-tight">
                <label className="check-row">
                  <input type="checkbox" checked={exposeMetrics} onChange={e => setExposeMetrics(e.target.checked)}/>
                  <span>App exposes Prometheus metrics</span>
                </label>
                {exposeMetrics && (
                  <div className="field-row">
                    <label className="field">
                      <span>Scrape target (host:port)</span>
                      <input value={scrapeTarget} onChange={e => setScrapeTarget(e.target.value)} placeholder="host.docker.internal:8080"/>
                    </label>
                    <label className="field">
                      <span>Metrics path</span>
                      <input value={metricsPath} onChange={e => setMetricsPath(e.target.value)} placeholder="/metrics"/>
                    </label>
                  </div>
                )}
              </div>
            )}

            {(validationError || register.error) && (
              <p className="alert" role="alert">{validationError ?? register.error?.message}</p>
            )}

            <div className="modal-actions">
              <button type="button" className="button" onClick={onClose}>Cancel</button>
              <button type="submit" className="button primary" disabled={register.isPending}>
                {register.isPending ? 'Generating…' : 'Generate connector'}
              </button>
            </div>
          </form>
        )}

        {step === 2 && bundle && (
          <div className="stack">
            <p>{bundle.summary}</p>
            <p className="notice">The ingest token is shown once in this bundle. Rotate it from App detail if you need a replacement later.</p>

            <div className="stack-tight">
              <div className="section-line">
                <h3>Run command</h3>
                <button type="button" className="button subtle" onClick={() => copyText('cmd', bundle.command)}>
                  <Clipboard size={14}/>{copiedKey === 'cmd' ? 'Copied' : 'Copy command'}
                </button>
              </div>
              <pre className="logs">{bundle.command}</pre>
            </div>

            {bundle.files.length > 0 && (
              <div className="stack-tight">
                <div className="section-line">
                  <div className="tab-row" role="tablist">
                    {bundle.files.map((file, idx) => (
                      <button
                        type="button"
                        key={file.path}
                        role="tab"
                        aria-selected={activeFile === idx}
                        className={`button subtle ${activeFile === idx ? 'primary' : ''}`}
                        onClick={() => setActiveFile(idx)}
                      >
                        {file.path}
                      </button>
                    ))}
                  </div>
                  <button
                    type="button"
                    className="button subtle"
                    onClick={() => copyText(bundle.files[activeFile].path, bundle.files[activeFile].content)}
                  >
                    <Clipboard size={14}/>{copiedKey === bundle.files[activeFile].path ? 'Copied' : 'Copy file'}
                  </button>
                </div>
                <pre className="logs">{bundle.files[activeFile].content}</pre>
              </div>
            )}

            {(bundle.notes?.length ?? 0) > 0 && (
              <ul className="plain-list">
                {bundle.notes?.map((note, idx) => <li key={idx} className="muted">{note}</li>)}
              </ul>
            )}

            <div className="modal-actions">
              <button type="button" className="button" onClick={onClose}>Close</button>
              <button
                type="button"
                className="button primary"
                onClick={() => { setWaitingSince(Date.now()); setTimedOut(false); setStep(3) }}
              >
                Check connection
              </button>
            </div>
          </div>
        )}

        {step === 3 && createdAppId && (
          <div className="stack">
            <ul className="timeline">
              <li>
                <Indicator status={heartbeatDone ? 'done' : 'running'}/>
                <div>
                  <strong>Connector heartbeat</strong>
                  <p>{envType === 'kubernetes' ? 'Managed cluster telemetry active' : heartbeatDone ? `Seen on ${liveApp?.connector?.host ?? 'host'}` : 'Waiting for /agent/v1/heartbeat'}</p>
                </div>
              </li>
              <li>
                <Indicator status={logsDone ? 'done' : 'running'}/>
                <div>
                  <strong>Logs arriving</strong>
                  <p>{logsDone ? 'Recent log lines detected in Loki' : 'Waiting for Promtail log stream'}</p>
                </div>
              </li>
              <li>
                <Indicator status={metricsDone ? 'done' : 'running'}/>
                <div>
                  <strong>Metrics arriving</strong>
                  <p>{metricsDone ? 'Target metrics visible in Prometheus' : 'Waiting for metrics scrape'}</p>
                </div>
              </li>
            </ul>

            {isConnected && (
              <div className="notice" role="status">
                <Check size={16}/>
                <strong>{liveApp?.name} is connected</strong>
                <span>({label(liveApp?.status)})</span>
              </div>
            )}

            {timedOut && !isConnected && (
              <div className="alert" role="alert">
                <div>
                  <strong>No telemetry received within 90 seconds.</strong>
                  <p>Check that the connector can reach the Autoheal backend URL (<code>host.docker.internal:8000</code> on Docker), port 8000 is open on the host firewall, and container names match.</p>
                </div>
              </div>
            )}

            {rotate.error && <p className="alert" role="alert">{rotate.error.message}</p>}

            <div className="modal-actions">
              <button type="button" className="button" onClick={() => rotate.mutate(createdAppId)} disabled={rotate.isPending}>
                <RefreshCw size={14}/>{rotate.isPending ? 'Regenerating…' : 'Regenerate snippet'}
              </button>
              {isConnected ? (
                <button type="button" className="button primary" onClick={() => onOpenApp(createdAppId)}>
                  Open app
                </button>
              ) : (
                <button type="button" className="button" onClick={onClose}>
                  Done for now
                </button>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
