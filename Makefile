# Everything here runs against a local emulator with dummy credentials.
# No target can reach real AWS: see scripts/preflight.sh and infra/envs/local/provider.tf.

SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

-include .env

EMULATOR_PORT ?= 45670
AGENT_PORT    ?= 45671
GATEWAY_PORT  ?= 45672
MODEL         ?= scripted
LAMBDA_ARCH   ?= $(shell docker info --format '{{.Architecture}}' 2>/dev/null | sed -e 's/aarch64/arm64/' -e 's/amd64/x86_64/')

# --- the sandbox ------------------------------------------------------------------
# Dummy credentials, an explicit loopback endpoint, empty credential files, and no
# profile. Exported to every recipe; preflight.sh re-checks them before each use.
SANDBOX := $(CURDIR)/.run/sandbox
unexport AWS_PROFILE AWS_DEFAULT_PROFILE AWS_SESSION_TOKEN AWS_ROLE_ARN AWS_WEB_IDENTITY_TOKEN_FILE AWS_SECURITY_TOKEN
export AWS_ACCESS_KEY_ID           := test
export AWS_SECRET_ACCESS_KEY       := test
export AWS_REGION                  := us-east-1
export AWS_DEFAULT_REGION          := us-east-1
export AWS_SHARED_CREDENTIALS_FILE := $(SANDBOX)/credentials
export AWS_CONFIG_FILE             := $(SANDBOX)/config
export AWS_EC2_METADATA_DISABLED   := true
export AWS_ENDPOINT_URL            := http://localhost:$(EMULATOR_PORT)
export EMULATOR_PORT AGENT_PORT GATEWAY_PORT
# Progress lines appear as they happen, also when output is piped (CI logs).
export PYTHONUNBUFFERED            := 1

COMPOSE   := docker compose
TERRAFORM := $(COMPOSE) run --rm -T terraform
TF_VARS   := -var lambda_architecture=$(LAMBDA_ARCH)
PY        := uv run python

.PHONY: help
help: ## List targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

.PHONY: setup
setup: ## Install the Python environment from uv.lock
	uv sync --frozen

.PHONY: sandbox preflight
sandbox:
	@mkdir -p $(SANDBOX) .run/traces && : > $(SANDBOX)/credentials && : > $(SANDBOX)/config

preflight: sandbox ## Check that nothing can reach real AWS
	@./scripts/preflight.sh

# --- the local stack --------------------------------------------------------------

.PHONY: up down logs
up: preflight ## Start the emulator and wait until it is healthy
	$(COMPOSE) up -d --wait floci
	@curl -fsS $(AWS_ENDPOINT_URL)/_floci/health | $(PY) -c "import json,sys; d=json.load(sys.stdin); print('emulator: floci', d['version'], d['edition'])"

down: ## Stop the stack and delete all of its state
	$(COMPOSE) --profile tools down -v --remove-orphans
	@rm -rf infra/envs/local/terraform.tfstate infra/envs/local/terraform.tfstate.backup .run

logs: ## Tail the gateway and agent logs
	$(COMPOSE) logs -f gateway agent

# --- build and deploy -------------------------------------------------------------

.PHONY: build deploy outputs seed services destroy
build: ## Build the Lambda package for the tool functions (build/tools.zip)
	$(PY) scripts/build_lambdas.py

deploy: preflight build ## terraform apply to the emulator, seed it, then start the gateway and the agent
	$(TERRAFORM) init -input=false
	$(TERRAFORM) apply -input=false -auto-approve $(TF_VARS)
	@$(MAKE) --no-print-directory outputs seed services

outputs: preflight
	@$(TERRAFORM) output -json > .run/outputs.json

seed: preflight ## Create the test users, reset the tables and write .run/stack.env
	$(PY) -m servicing.evals.seed

services: preflight ## Build the runtime image and (re)start the gateway and the agent
	$(COMPOSE) up -d --build --wait --force-recreate gateway agent
	@curl -fsS http://localhost:$(AGENT_PORT)/ping && echo "  agent runtime: http://localhost:$(AGENT_PORT)/invocations"

destroy: preflight ## terraform destroy against the emulator
	$(TERRAFORM) destroy -input=false -auto-approve $(TF_VARS)

# --- the proof --------------------------------------------------------------------

.PHONY: demo e2e eval
demo: preflight ## Five requests through the stack, printed step by step
	$(PY) -m servicing.evals.demo

e2e: preflight ## Integration tests against the running stack
	uv run pytest tests/integration -m integration

eval: preflight ## The evaluation gate; writes results/eval.json and results/eval.md, non-zero on any failure
	$(PY) -m servicing.evals.run --model $(MODEL) $(EVAL_ARGS)

# --- quality ----------------------------------------------------------------------

.PHONY: test lint typecheck fmt tf-fmt tf-validate check
test: ## Unit tests (no Docker)
	uv run pytest

lint: ## ruff (lint and format check) and mypy
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

typecheck: ## mypy only (also part of lint)
	uv run mypy

fmt: ## Format Python and Terraform
	uv run ruff format .
	uv run ruff check --fix .
	$(COMPOSE) run --rm -T -w /workspace/infra terraform fmt -recursive

tf-fmt: ## terraform fmt -check
	$(COMPOSE) run --rm -T -w /workspace/infra terraform fmt -check -recursive -diff

tf-validate: build ## terraform validate on both roots (no credentials, no backend)
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/local terraform init -backend=false -input=false >/dev/null
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/local terraform validate
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform init -backend=false -input=false >/dev/null
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform validate

check: lint test tf-fmt tf-validate ## Everything that does not need the emulator
