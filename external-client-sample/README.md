# Payments & Inventory API (Standalone External Client)

Standalone FastAPI + SQLite service representing an untouched customer application outside Autoheal.

## Endpoints
- `GET /health`, `GET /ready`, `GET /metrics` (Prometheus metrics)
- `POST /payments`, `GET /payments/{id}`, `POST /refunds`
- `GET /inventory/{sku}`, `POST /inventory/{sku}/reserve`
- `POST /reports/export`

## Run with Docker Compose
```sh
docker compose up -d --build
python3 loadgen.py --mode normal --duration 15
```

## Run on Kubernetes
```sh
docker build -t external-payments-api:dev .
kubectl apply -f k8s/deployment.yaml
```

## Run on a Linux VM (systemd)
```sh
sudo bash install_vm.sh
```
