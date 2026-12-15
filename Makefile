SHELL := /bin/bash
.PHONY: setup infra verify-infra forward backend frontend saas-up test real-test smoke reset-db

setup:
	bash scripts/setup.sh

infra:
	bash infra/scripts/bootstrap.sh
	@mkdir -p data
	@nohup bash infra/scripts/port_forward.sh >data/forward.log 2>&1 </dev/null &

forward:
	bash infra/scripts/port_forward.sh

verify-infra:
	bash scripts/01_verify_infra.sh

backend:
	bash scripts/start-backend.sh

frontend:
	cd frontend && npm run dev

saas-up: infra
	@mkdir -p data
	@nohup bash scripts/start-backend.sh >data/backend.log 2>&1 </dev/null &
	@echo "Backend started (logs: data/backend.log). Run 'make frontend' for the console."

test:
	.venv/bin/pytest -q

real-test:
	bash scripts/run_real_client_test.sh --env docker

smoke:
	bash scripts/smoke.sh

reset-db:
	rm -f data/autoheal.db data/autoheal.db-wal data/autoheal.db-shm
	@echo "Reset data/autoheal.db"
