# API Contract (Autoheal SaaS v0.2)

Base URL: `http://localhost:8000`. All `/api/v1/*` routes except `POST /api/v1/tenants` require `Authorization: Bearer <admin_token>`. Cross-tenant lookups return `404`. All `/agent/v1/*` and `/ingest/v1/*` routes require `Authorization: Bearer <ingest_token>`. `/api/v1/simulate*` routes have been removed (`404`). [OpenAPI specification](openapi.json)

## Public & Workspace Endpoints

| Method | Path | Auth | Behavior |
| --- | --- | --- | --- |
| GET | `/health` | Public | Minimal service reachability (`backend`, `prometheus`, `loki`, `groq`, `cluster`). |
| POST | `/api/v1/tenants` | Public (rate-limited) | Body `{name}`. Returns `{tenant, admin_token}` once (`201`). |
| GET | `/api/v1/tenant` | Admin token | Current workspace metadata and settings. |
| DELETE | `/api/v1/tenant` | Admin token | Deletes the current workspace and cascades apps, incidents, signals, budgets, and actions. |
| GET | `/api/v1/settings` | Admin token | Current per-tenant settings (`autoheal_enabled`, `dry_run`, `require_approval`, `llm_enabled`, `webhook_url`). |
| POST | `/api/v1/settings` | Admin token | Partial update of per-tenant settings. |
| POST | `/api/v1/settings/autoheal` | Admin token | Compatibility toggle `{enabled}`. |

## Apps & Onboarding Endpoints

| Method | Path | Auth | Behavior |
| --- | --- | --- | --- |
| POST | `/api/v1/apps` | Admin token | Registers an app (`kubernetes`, `docker`, or `vm`) and returns `{app, onboarding}` with the ingest token shown once (`201`). |
| GET | `/api/v1/apps` | Admin token | Lists tenant apps with `status` and `connector` health (`last_seen`, `version`, `host`, `logs_flowing`, `metrics_flowing`). |
| GET | `/api/v1/apps/{id}` | Admin token | App detail and live connector status (`404` across tenants). |
| DELETE | `/api/v1/apps/{id}` | Admin token | Deregisters the app and stops monitoring/healing (`404` across tenants). |
| POST | `/api/v1/apps/{id}/rotate-token` | Admin token | Rotates ingest token and returns a fresh onboarding bundle (`token_shown_once`). |

## Incidents & Stats Endpoints

| Method | Path | Auth | Behavior |
| --- | --- | --- | --- |
| GET | `/api/v1/incidents` | Admin token | Tenant incidents newest first; optional `status` and `app` filters. |
| GET | `/api/v1/incidents/{id}` | Admin token | Incident detail including `tenant_id`, `env_type`, `target`, `executor`, `supported_actions`, `recurrence`, evidence, diagnosis, judge, hooks, steps, verification. |
| POST | `/api/v1/incidents/{id}/approve` | Admin token | Approves an `awaiting_approval` incident (`404` across tenants). |
| GET | `/api/v1/stats` | Admin token | Tenant-scoped app and incident summary metrics. |

## Edge Agent & Ingest Gateway Endpoints

| Method | Path | Auth | Behavior |
| --- | --- | --- | --- |
| POST | `/agent/v1/heartbeat` | Ingest token | Records `{version, host, env_type, targets, capabilities}` and updates connector `last_seen`. |
| GET | `/agent/v1/actions/next?wait=20` | Ingest token | Long-polls (`0..25s`) for pending typed actions targeting this app. |
| POST | `/agent/v1/actions/{id}/result` | Ingest token | Submits `{status: ok\|failed\|rejected, detail, before, after}` for a delivered action. |
| POST | `/ingest/v1/loki/push` | Ingest token | Authenticated pass-through to Loki `/loki/api/v1/push` preserving `Content-Type` and `Content-Encoding`. |
| POST | `/ingest/v1/prom/write` | Ingest token | Authenticated pass-through to Prometheus `/api/v1/write` remote-write receiver. |

## Validation & Token Rules

- Identifiers (`tenant name`, `app name`, `namespace`, `workload`, `container_name`, `unit`) must match `^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$` without `..` (invalid values return `422`).
- Tokens follow `ah_<8-char-id>_<secret>`, are stored only as SHA-256 hashes + short prefixes, and are compared with `hmac.compare_digest`.
- After schema edits, run `.venv/bin/python scripts/export_openapi.py` and `npm --prefix frontend run generate:types`.
