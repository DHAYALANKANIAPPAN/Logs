import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Clipboard, RefreshCw, RotateCcw, Trash2 } from 'lucide-react'
import { api } from './api'
import { Badge, Meter, Panel, clock, label } from './ui'
import type { AppRegistered, Incident, OnboardingBundle, Workload } from './types'

export function AppDetail({
  app,
  incidents,
  onBack,
  onOpenIncident,
}: {
  app: Workload
  incidents: Incident[]
  onBack: () => void
  onOpenIncident: (id: string) => void
}) {
  const client = useQueryClient()
  const [confirmRemove, setConfirmRemove] = useState(false)
  const [rotatedBundle, setRotatedBundle] = useState<OnboardingBundle | null>(null)
  const [budgetResetMsg, setBudgetResetMsg] = useState('')
  const [copied, setCopied] = useState(false)

  const rotate = useMutation({
    mutationFn: () => api<AppRegistered>(`/apps/${app.id}/rotate-token`, { method: 'POST', body: {} }),
    onSuccess: data => {
      setRotatedBundle(data.onboarding)
      void client.invalidateQueries({ queryKey: ['/apps'] })
    },
  })

  const resetBudget = useMutation({
    mutationFn: () => api<{ detail: string }>(`/apps/${app.id}/reset-budget`, { method: 'POST', body: {} }),
    onSuccess: data => {
      setBudgetResetMsg(data.detail)
      void client.invalidateQueries({ queryKey: ['/apps'] })
      void client.invalidateQueries({ queryKey: ['/incidents'] })
      void client.invalidateQueries({ queryKey: ['/stats'] })
    },
  })

  const remove = useMutation({
    mutationFn: () => api(`/apps/${app.id}`, { method: 'DELETE' }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ['/apps'] })
      await client.invalidateQueries({ queryKey: ['/incidents'] })
      await client.invalidateQueries({ queryKey: ['/stats'] })
      onBack()
    },
  })

  const appIncidents = incidents.filter(inc => inc.app_id === app.id || inc.app === app.name)

  async function copyCommand(text: string) {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  return (
    <div className="stack">
      <div className="with-action">
        <button type="button" className="button" onClick={onBack}><ArrowLeft size={15}/>Back to apps</button>
        <div className="badge-row">
          <button type="button" className="button" onClick={() => { setBudgetResetMsg(''); resetBudget.mutate() }} disabled={resetBudget.isPending}>
            <RotateCcw size={15}/>{resetBudget.isPending ? 'Resetting…' : 'Reset heal budget'}
          </button>
          <button type="button" className="button" onClick={() => rotate.mutate()} disabled={rotate.isPending}>
            <RefreshCw size={15}/>{rotate.isPending ? 'Rotating…' : 'Rotate token'}
          </button>
          <button type="button" className="button" onClick={() => setConfirmRemove(true)} disabled={remove.isPending}>
            <Trash2 size={15}/>Remove app
          </button>
        </div>
      </div>

      {budgetResetMsg && <p className="notice" role="status">{budgetResetMsg}</p>}

      {confirmRemove && (
        <div className="confirmation panel" role="alert">
          <span>Remove <strong>{app.name}</strong> and stop monitoring and healing it?</span>
          <button type="button" className="button" onClick={() => setConfirmRemove(false)} disabled={remove.isPending}>Cancel</button>
          <button type="button" className="button primary" onClick={() => remove.mutate()} disabled={remove.isPending}>
            {remove.isPending ? 'Removing…' : 'Confirm remove'}
          </button>
        </div>
      )}

      {(rotate.error || resetBudget.error || remove.error) && (
        <p className="alert" role="alert">{(rotate.error ?? resetBudget.error ?? remove.error)?.message}</p>
      )}

      {rotatedBundle && (
        <Panel title="Rotated connector token (shown once)">
          <p>{rotatedBundle.summary}</p>
          <div className="section-line" style={{ marginTop: 10 }}>
            <code>{rotatedBundle.command}</code>
            <button type="button" className="button subtle" onClick={() => copyCommand(rotatedBundle.command)}>
              <Clipboard size={14}/>{copied ? 'Copied' : 'Copy command'}
            </button>
          </div>
          {rotatedBundle.files.map(file => (
            <div key={file.path} style={{ marginTop: 12 }}>
              <strong>{file.path}</strong>
              <pre className="logs">{file.content}</pre>
            </div>
          ))}
        </Panel>
      )}

      <div className="detail-heading">
        <div>
          <div className="detail-id">
            <code>{app.id}</code>
            <Badge value={app.env_type}>{label(app.env_type)}</Badge>
            <Badge value={app.status}/>
          </div>
          <h2>{app.name}</h2>
          <dl className="facts target-facts">
            {Object.entries(app.target).filter(([, value]) => value != null).map(([field, value]) => (
              <div key={field}><dt>{label(field)}</dt><dd><code>{String(value)}</code></dd></div>
            ))}
          </dl>
        </div>
      </div>

      <div className="decision-grid">
        <Panel title="Connector health">
          <dl className="facts">
            <div><dt>Host</dt><dd>{app.connector.host ?? 'Cluster'}</dd></div>
            <div><dt>Agent version</dt><dd>{app.connector.version ?? '—'}</dd></div>
            <div><dt>Last heartbeat</dt><dd>{app.connector.last_seen ? clock(app.connector.last_seen) : '—'}</dd></div>
            <div><dt>Logs flowing</dt><dd>{app.connector.logs_flowing ? 'Yes' : 'No'}</dd></div>
            <div><dt>Metrics flowing</dt><dd>{app.connector.metrics_flowing ? 'Yes' : 'No'}</dd></div>
            <div><dt>Last telemetry</dt><dd>{app.last_telemetry_at ? clock(app.last_telemetry_at) : '—'}</dd></div>
          </dl>
        </Panel>
        <Panel title="Resource snapshot">
          <div className="workload-pods" style={{ marginTop: 0 }}>
            <span>Ready units</span>
            <strong>{app.pods.ready} / {app.pods.total}</strong>
          </div>
          <Meter name="CPU" value={app.metrics.cpu_pct}/>
          <Meter name="Memory" value={app.metrics.mem_pct}/>
          <p className="muted" style={{ marginTop: 10 }}>{app.metrics.restarts_1h} restarts in 1h</p>
        </Panel>
      </div>

      <Panel title="Recent incidents">
        {appIncidents.length ? (
          <ul className="feed">
            {appIncidents.map(inc => (
              <li key={inc.id}>
                <button type="button" onClick={() => onOpenIncident(inc.id)}>
                  <span className={`feed-dot tone-${inc.severity.toLowerCase()}`}/>
                  <span>
                    <strong>{label(inc.signal.rule_id)}</strong>
                    <small>{inc.executor} · {clock(inc.detected_at)}</small>
                  </span>
                  <Badge value={inc.status}/>
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No incidents recorded for this app.</p>
        )}
      </Panel>
    </div>
  )
}
