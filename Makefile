# One-command setup and checks for the whole repo: two Python services on uv
# (backend/, actions/; each has its own pyproject.toml + uv.lock) and the Nuxt
# frontend on pnpm (frontend/). Needs uv, pnpm 10 and Node from .nvmrc.

SERVICES := backend actions

.PHONY: setup test lint build dev-backend dev-actions dev-frontend

setup:
	@for s in $(SERVICES); do (cd $$s && uv sync --frozen) || exit 1; done
	cd frontend && pnpm install --frozen-lockfile

# What CI's backend, actions and frontend jobs run.
test: lint
	cd backend && uv run --frozen python app/vendor/mcp_oauth/check_vendored.py --version 0.1.1
	cmp backend/app/signing.py actions/app/signing.py
	@for s in $(SERVICES); do (cd $$s && uv run --frozen pytest -q) || exit 1; done
	cd frontend && pnpm test
	cd timelock && test -z "$$(gofmt -l .)" && go vet ./... && go test -count=1 ./...

lint:
	@for s in $(SERVICES); do (cd $$s && uv run --frozen ruff check .) || exit 1; done

build:
	cd frontend && pnpm build && pnpm build:check

dev-backend:
	cd backend && uv run --frozen uvicorn app.main:app --reload --port 8000

dev-actions:
	cd actions && CONTROL_ACTIONS_SIGNING_SECRET=dev CONTROL_ACTIONS_ALLOWED_EMAILS=me@example.com \
	  CONTROL_ACTIONS_DB=/tmp/audit.db uv run --frozen uvicorn app.main:create_app --factory --port 8001

dev-frontend:
	cd frontend && pnpm dev
