# Pharma Catalog

This standalone research workbench uses Shudhanshu Singh’s A–Z Medicine Dataset of India from Kaggle. It offers brand, manufacturer and composition search, paginated results, category summaries and a JSON export. The data describes listed products, composition labels, packs, catalog prices and source-reported discontinuation. [Kaggle dataset](https://www.kaggle.com/datasets/shudhanshusingh/az-medicine-dataset-of-india)

## Enterprise use case

Chimera Technologies describes work on a pharmaceutical research platform that combined production stability, workflow automation and human review. Its pharma governance case study also describes Prometheus monitoring and structured exception review. This reference workload applies those themes to catalog research and operational continuity. Analysts can look up formulations and run exports, while operators can inspect workload saturation, review a bounded change and see the recovery checks in Autoheal. [Research platform case study](https://www.chimeratechnologies.com/casestudies/replacing-manual-research-with-an-ai-powered-enterprise-platform-for-a-us-pharma-company/) · [Platform governance case study](https://www.chimeratechnologies.com/casestudies/improving-user-attribution-across-an-enterprise-ai-agent-platform-for-a-us-pharma-company/)

## Import and run

The import supports Kaggle credentials in `~/.kaggle/kaggle.json` or `KAGGLE_USERNAME` and `KAGGLE_KEY`. This dataset is available through Kaggle's public API using `--public`. The import records the source URL, archive SHA-256, member name and row count in the resulting read-only SQLite catalog. The downloaded data and generated database are kept out of Git.

```sh
python3 external-pharma/import_kaggle.py --public
bash external-pharma/deploy.sh
.local/bin/kubectl --kubeconfig .local/kubeconfig -n pharma-demo port-forward service/pharma-catalog 8083:8080
```

Open `http://127.0.0.1:8083`. The Deployment uses a dedicated `pharma-demo` namespace, a 96 MiB starting memory limit and Kubernetes health probes. A ServiceMonitor scrapes `/metrics` and Promtail collects JSON request logs from stdout.

## Verify Kubernetes recovery

Start Autoheal and sign in to a dedicated workspace. Supply that workspace’s token through `AUTOHEAL_ADMIN_TOKEN` or the hidden prompt. The verification script forwards the lab service on a separate loopback port, registers `pharma-demo/pharma-catalog` through the standard Kubernetes onboarding API, and requests the same large catalog export a bounded number of times. It checks the memory incident, typed Kubernetes action, live Deployment limit, completed verification and successful replay of the same export.

```sh
.venv/bin/python external-pharma/verify_recovery.py
```

Open the corresponding incident from the workspace’s **Incidents** view to inspect policy review, resource mutation and post-heal checks. For another run on the same registration, allow the one-hour recurrence window to expire. Reapply the lab manifest to restore the starting limit and let telemetry settle before replaying the exports.
