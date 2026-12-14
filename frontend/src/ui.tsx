import { AlertCircle, Check, Circle } from 'lucide-react'
import type { ReactNode } from 'react'

export const label = (value?: string | null) => value ? value.replaceAll('_', ' ').replace(/^./, initial => initial.toUpperCase()) : '—'
export const clock = (value: string) => new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
export const percent = (value: number | null | undefined) => value == null ? '—' : `${Math.round(value)}%`
export const duration = (value?: number | null) => value == null ? '—' : value >= 60 ? `${Math.floor(value / 60)}m ${Math.round(value % 60)}s` : `${Math.round(value)}s`

export function Badge({ value, children }: { value: string; children?: ReactNode }) {
  return <span className={`badge tone-${value.toLowerCase()}`}>{children ?? label(value.toLowerCase())}</span>
}
export function Panel({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) {
  return <section className="panel"><div className="panel-heading"><h2>{title}</h2>{action}</div>{children}</section>
}
export function Meter({ value, name }: { value: number | null | undefined; name: string }) {
  return <div className="meter-row"><span>{name}</span><div className="meter"><div style={{ width: `${Math.min(value ?? 0, 100)}%` }} className={value != null && value >= 90 ? 'meter-alert' : ''}/></div><span>{percent(value)}</span></div>
}
export function Indicator({ status }: { status: string }) {
  if (status === 'done') return <Check size={16} className="text-good"/>
  if (status === 'failed') return <AlertCircle size={16} className="text-bad"/>
  return <Circle size={14} className={status === 'running' ? 'text-cyan' : 'muted'}/>
}
