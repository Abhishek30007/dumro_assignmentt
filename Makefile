# Optional shortcuts. The README gives the same commands for PowerShell.
# Targets start working as their sections land (see docs/ACTION_PLAN.md).
.PHONY: up down test e2e

# PowerShell: docker compose up --build
up:
	docker compose up --build

# PowerShell: docker compose down
down:
	docker compose down

# PowerShell: cd backend; python -m pytest -q; cd ..
test:
	cd backend && python -m pytest -q

# PowerShell: python scripts\verify_e2e.py
e2e:
	python scripts/verify_e2e.py
