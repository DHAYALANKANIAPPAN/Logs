import { useState } from 'react'
import { Check, Clipboard, X } from 'lucide-react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from './api'
import { Badge, Indicator, Panel, clock, duration, label, percent } from './ui'
import type { Incident } from './types'
import JudgeScore from './JudgeScore'

const stages = ['detected', 'diagnosed', 'judged', 'healing', 'verifying', 'resolved']
const stageByStatus: Record<Incident['status'], number> = {
  detected: 0,
  diagnosing: 1,
  judging: 2,
  awaiting_approval: 2,
  healing: 3,
  verifying: 4,
  resolved: 5,
  escalated: 2,
  failed: 4,
}

function Pipeline({ incident }: { incident: Incident }) {
  const terminalError = incident.status === 'escalated' || incident.status === 'failed'
  const lastStage = incident.healing_steps.map(step => stages.indexOf(step.stage ?? '')).filter(index => index >= 0 && index < 5).at(-1)
  const current = terminalError && lastStage != null ? lastStage : stageByStatus[incident.status]
  return (
    <section className="pipeline panel" aria-label="Incident pipeline">
      <ol>
        {stages.map((stage, index) => {
          const start = incident.healing_steps.find(step => step.stage === stage)?.ts
          const end = incident.healing_steps.find(step => step.stage === stages[index + 1])?.ts
          const elapsed = start && end ? (Date.parse(end) - Date.parse(start)) / 1000 : null
          const tone = index < current ? 'complete' : index > current ? '' : terminalError ? incident.status : 'current'
          return (
            <li key={stage} className={tone} aria-current={index === current ? 'step' : undefined}>
              <span className="pipeline-dot">
                {index < current || (index === current && incident.verified) ? <Check size={13}/> : index === current && terminalError ? <X size={13}/> : null}
              </span>
              <strong>{label(stage)}</strong>
              <small>{index === current && incident.status !== stage ? label(incident.status) : index < current && elapsed != null ? duration(elapsed) : '\u00a0'}</small>
            </li>
          )
        })}
      </ol>
      {terminalError && incident.outcome_reason && <p>{incident.outcome_reason}</p>}
    </section>
  )
}

function Evidence({ incident }: { incident: Incident }) {
  const [copied, setCopied] = useState(false)
  const { logs, metrics, rollout, matched_pattern: pattern } = incident.evidence
  async function copy() {
    try {
      await navigator.clipboard.writeText(logs.join('\n'))
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }
  return (
    <Panel title="Signal and evidence">
      <p className="signal">
        <Badge value={incident.severity}/>
        <strong>{label(incident.signal.rule_id)}</strong>
        <span className="muted">{incident.signal.matched}</span>
      </p>
      <div className="section-line">
        <h3>Recent logs</h3>
        <button type="button" className="button subtle" disabled={!logs.length} onClick={copy}>
          <Clipboard size={14}/>{copied ? 'Copied' : 'Copy logs'}
        </button>
      </div>
      <pre className="logs">
        {logs.length
          ? logs.map((line, index) => {
              const match = pattern ? line.toLowerCase().indexOf(pattern.toLowerCase()) : -1
              return (
                <span key={index}>
                  {match < 0 || !pattern ? line : <>{line.slice(0, match)}<mark>{line.slice(match, match + pattern.length)}</mark>{line.slice(match + pattern.length)}</>}
                  {'\n'}
                </span>
              )
            })
          : 'No correlated log lines.'}
      </pre>
      <h3>Metrics snapshot</h3>
      <dl className="facts">
        {Object.entries(metrics).map(([key, value]) => (
          <div key={key}>
            <dt>{label(key)}</dt>
            <dd>{value ?? '—'}</dd>
          </div>
        ))}
      </dl>
      {rollout && (
        <>
          <h3>Rollout context</h3>
          <dl className="facts rollout">
            <div><dt>Revision</dt><dd>{rollout.revision}</dd></div>
            <div><dt>Age at detection</dt><dd>{duration(rollout.age_seconds)}</dd></div>
            <div><dt>Current image</dt><dd><code>{rollout.current_image ?? '—'}</code></dd></div>
            <div><dt>Previous image</dt><dd><code>{rollout.previous_image ?? '—'}</code></dd></div>
          </dl>
        </>
      )}
    </Panel>
  )
}

export function IncidentDetail({ incident }: { incident: Incident }) {
  const client = useQueryClient()
  const approve = useMutation({
    mutationFn: () => api(`/incidents/${incident.id}/approve`, { method: 'POST', body: {} }),
    onSuccess: () => client.invalidateQueries(),
  })
  const { diagnosis, judge, hooks, verification } = incident
  const envType = incident.env_type ?? 'kubernetes'
  const executor = incident.executor ?? 'k8s'
  const recurrence = incident.recurrence ?? 0

  return (
    <div className="details">
      <div className="detail-heading">
        <div>
          <div className="detail-id">
            <code>{incident.id}</code>
            <Badge value={incident.status}/>
            <Badge value={envType}>{label(envType)}</Badge>
            <code>{executor}</code>
            {recurrence >= 2 && <Badge value="warning">{recurrence}x in 1h</Badge>}
          </div>
          <h2>{incident.app}</h2>
          <p>{envType === 'kubernetes' ? incident.namespace : label(envType)} · {clock(incident.detected_at)}</p>
        </div>
        {incident.status === 'awaiting_approval' && (
          <button type="button" className="button primary" disabled={approve.isPending} onClick={() => approve.mutate()}>
            {approve.isPending ? 'Approving…' : 'Approve fix'}
          </button>
        )}
      </div>
      {approve.error && <p role="alert" className="text-bad">{approve.error.message}</p>}
      <Pipeline incident={incident}/>
      <Evidence incident={incident}/>
      <div className="decision-grid">
        <Panel title="Root cause" action={diagnosis && <Badge value={diagnosis.source}>{diagnosis.source === 'ai' ? 'AI' : 'Rule fallback'}</Badge>}>
          {diagnosis ? (
            <>
              <p>{diagnosis.root_cause}</p>
              <p className="muted">{diagnosis.recommended_action}</p>
              <div className="badge-row">
                <Badge value={diagnosis.action_type}/>
                {diagnosis.model_used && <code>{diagnosis.model_used}</code>}
              </div>
              <div className="confidence">
                <span>Confidence</span>
                <strong>{percent(diagnosis.confidence_score * 100)}</strong>
                <div className="meter"><div style={{ width: percent(diagnosis.confidence_score * 100) }}/></div>
              </div>
            </>
          ) : (
            <p className="muted">Waiting for diagnosis.</p>
          )}
        </Panel>
        <Panel title="Judge verdict" action={judge && <Badge value={judge.verdict}>{label(judge.verdict.toLowerCase())}</Badge>}>
          {judge ? (
            <>
              <div className="judge-summary">
                <JudgeScore score={judge.score}/>
                <div>
                  <p>Blast radius <Badge value={judge.blast_radius}>{label(judge.blast_radius.toLowerCase())}</Badge></p>
                  <p className="muted">{judge.model_used ? <code>{judge.model_used}</code> : 'Policy fallback'}</p>
                </div>
              </div>
              <p>{judge.reasoning}</p>
              {judge.modified_action_type && <Badge value={judge.modified_action_type}/>}
              {judge.policy_note && <p className="policy-note">{judge.policy_note}</p>}
            </>
          ) : (
            <p className="muted">Waiting for the safety review.</p>
          )}
        </Panel>
      </div>
      <Panel title="Hook audit timeline">
        {(['pre_heal', 'post_heal'] as const).map(phase => (
          <div className="timeline-group" key={phase}>
            <h3>{phase === 'pre_heal' ? 'Pre-heal' : 'Post-heal'}</h3>
            {hooks.some(hook => hook.phase === phase) ? (
              <ol className="timeline">
                {hooks.filter(hook => hook.phase === phase).map((hook, index) => (
                  <li key={index}>
                    <Indicator status={hook.status}/>
                    <div><strong>{label(hook.name)}</strong><p>{hook.detail || label(hook.status)}</p></div>
                    <time>{clock(hook.ts)}</time>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="muted">No hooks recorded.</p>
            )}
          </div>
        ))}
      </Panel>
      <Panel title="Execution steps">
        <ol className="timeline">
          {incident.healing_steps.map((step, index) => (
            <li key={index}>
              <Indicator status={step.status}/>
              <div><strong>{step.step}</strong>{step.detail && <p>{step.detail}</p>}</div>
              <time>{clock(step.ts)}</time>
            </li>
          ))}
        </ol>
      </Panel>
      <Panel title="Verification" action={<Badge value={incident.verified ? "verified" : verification.status}/>}>
        {verification.checks.length ? (
          <ul className="timeline">
            {verification.checks.map(check => (
              <li key={check.name}>
                <Indicator status={check.passed ? 'done' : 'failed'}/>
                <div><strong>{label(check.name)}</strong><p>{check.detail}</p></div>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No verification checks yet.</p>
        )}
      </Panel>
      {['resolved', 'escalated', 'failed'].includes(incident.status) && (
        <div className={`outcome tone-${incident.status}`}>
          <strong>{incident.verified ? `Resolved in ${duration(incident.time_to_heal_seconds)}` : label(incident.status)}</strong>
          <span>{incident.outcome_reason ?? label(incident.resolution)}</span>
        </div>
      )}
    </div>
  )
}
