import type { components } from './openapi'

type Schema = components['schemas']
type Present<T, K extends keyof T> = Omit<T, K> & Required<Pick<T, K>>

export type Settings = Schema['Settings']
export type Stats = Schema['Stats']
export type Health = Schema['Health']
export type Tenant = Schema['TenantView']
export type TenantCreated = Schema['TenantCreated']
export type EnvType = Schema['AppRegister']['env_type']
export type AppRegister = Schema['AppRegister']
export type AppRegistered = Schema['AppRegistered']
export type OnboardingBundle = Schema['OnboardingBundle']
export type LogEntry = Schema['LogEntry']
export type Workload = Present<Schema['AppView'], 'metrics' | 'pods' | 'connector'>
export type Incident = Omit<Present<Schema['Incident'], 'id' | 'detected_at'>, 'evidence' | 'hooks' | 'healing_steps' | 'verification'> & {
  evidence: Present<Schema['Evidence'], 'logs' | 'metrics'>
  hooks: Present<Schema['HookResult'], 'ts'>[]
  healing_steps: Present<Schema['Step'], 'ts'>[]
  verification: Present<Schema['Verification'], 'checks'>
}
