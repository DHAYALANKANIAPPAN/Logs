SHELL := /bin/bash
.PHONY: setup infra verify-infra forward backend frontend e2e smoke reset-demo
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
e2e:
	bash scripts/03_e2e_chaos.sh
smoke:
	bash scripts/smoke.sh
reset-demo:
	curl -fsS -X POST http://127.0.0.1:8000/api/v1/simulate/reset
	@printf '\n'
