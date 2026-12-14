# API contract

The API is available at `http://localhost:8000/api/v1`. The dashboard polls every three seconds. JSON models and enums are generated from the Pydantic schemas. [OpenAPI specification](openapi.json)

| Method | Path | Response and behavior |
| --- | --- | --- |
| GET | `/health` | Service reachability. Groq can report disabled, unconfigured or unreachable while the rest of the pipeline operates. |
| GET | `/apps` | Current workload inventory, health, resource metrics and most recent incident ID. |
| GET | `/incidents` | Incidents newest first. Optional `status` and `app` filters. App matches name or full workload ID. |
| GET | `/incidents/{incident_id}` | Signal, evidence, diagnosis, judge, hooks, steps, verification and outcome. |
| POST | `/incidents/{incident_id}/approve` | Records operator approval for an incident that is awaiting approval. |
| GET | `/stats` | Discovered and healthy app counts, incident counts, mean verified healing time and AI diagnosis share. |
| GET | `/simulate/scenarios` | Configured scenarios and whether each is active. |
| POST | `/simulate` | Accepts `{"scenario":"bad_release_crash","target_app":"demo/podinfo"}` and returns HTTP 202. |
| POST | `/simulate/reset` | Restores the demo baseline and stops running injections. Recorded incidents remain available. |
| GET | `/settings` | Current auto-heal, dry run, approval and LLM settings. |
| POST | `/settings` | Accepts the settings object or any subset of its fields. |
| POST | `/settings/autoheal` | Compatibility endpoint accepting `{"enabled":true}`. |

Timestamps are UTC ISO 8601. A missing optional metric is JSON null. The API returns a human-readable `detail` for an invalid operator action. Schema validation errors use FastAPI's field-error list.

After changing a schema, run `.venv/bin/python scripts/export_openapi.py` and `npm --prefix frontend run generate:types`.
