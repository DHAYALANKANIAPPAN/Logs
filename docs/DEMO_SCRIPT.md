# Five-minute live demo

## Before the demo

Run the infrastructure and backend gates, then start the dashboard. Confirm Podinfo shows two ready replicas. Keep the live incident view, a Grafana tab and a terminal available. A Groq key enables the AI segment when the credential and configured models are available.

## 0:00–0:35 · Show the baseline

Open **Overview**. Point to Podinfo, the connection indicators and zero current incidents. Explain that the platform discovers the workload and collects existing telemetry through Kubernetes, Prometheus and Loki.

## 0:35–2:00 · Recover a bad release

Open **Chaos lab** and trigger **Bad release**. Open the new **Crash loop** incident. Show the failing log excerpt and rollout revisions. Read the root cause and Judge verdict, then show the limits and timestamps through the audit and execution steps. When verification passes, point out the restored replicas, stable restarts, cleared rule and absence of fresh matching errors.

## 2:00–3:20 · Discover and heal another workload

Reset the demo and trigger **Memory leak**. Show **memleak-demo** appearing in the inventory. Open the OOM incident and show the memory increase from 128 MiB to 512 MiB. Explain the cap and show the verified result.

## 3:20–4:30 · Demonstrate the fallback

Enable the LLM in **Settings**. For a pre-rehearsed credential failure, open the saved bad-release incident with the **Rule fallback** badge and **Policy fallback** verdict. Show the recorded authentication error in the incident API if useful. To repeat it live, restart the backend with a deliberately invalid development credential, reset the demo and trigger **Bad release** again.

```sh
GROQ_API_KEY=deliberately-invalid-demo-key LLM_ENABLED=true make backend
```

## 4:30–5:00 · Show escalation and reset

Open the saved **Error rate high** incident. Read the operator reason and show that the pipeline escalated to the workload owner. Reset the demo and return to the healthy overview.

## If a network dependency fails

Keep the local dashboard, screenshots of a verified live incident and the E2E output from rehearsal available. Run the rule-only demo if Groq is unavailable. If the cluster is unavailable, use mock mode and identify the fixture data on screen. During rehearsal, record the overview, Judge decision, hook timeline and final verification banner for a short backup clip.
