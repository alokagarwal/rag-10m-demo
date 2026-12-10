# RAG for 10 million documents: the laptop demo.  Run `make help` for the steps.
PY      := .venv/bin/python
KUBE    := kubectl --kubeconfig terraform/kubeconfig
U       ?= alok
Q       ?= What is the pay rise this year?
N       ?= 10000
SKIP    ?= 0
# Intel Macs can only get PyTorch 2.2.2, so they install a fully pinned set that works with it
REQ     := $(shell [ "$$(uname -s)-$$(uname -m)" = "Darwin-x86_64" ] && echo requirements-intel-mac.txt || echo requirements.txt)

help:            ## Show the steps in order
	@grep -E '^[a-z-]+:.*##' Makefile | awk -F':.*## ' '{printf "  make %-14s %s\n", $$1, $$2}'

setup:           ## Python env + packages (with uv), and the local LLM
	@command -v uv >/dev/null || { echo "uv not found: brew install uv"; exit 1; }
	@echo "Installing $(REQ)"
	uv venv --python 3.11 --allow-existing .venv
	uv pip install --python $(PY) -r $(REQ)
	$(PY) -c "import torch, sentence_transformers, langgraph; print('python packages ok, torch', torch.__version__)"
	ollama pull llama3.2

up:              ## Create the cluster and deploy everything (first run takes several minutes)
	cd terraform && terraform init -upgrade
	cd terraform && terraform apply -auto-approve -target=kind_cluster.rag
	cd terraform && terraform apply -auto-approve
	@echo "Waiting for OpenSearch on localhost:9200 ..."
	@until curl -s localhost:9200 >/dev/null; do sleep 5; done; echo "OpenSearch is up"

index:           ## Create the docs-v1 index and point the docs alias at it
	$(PY) app/create_index.py v1

ingest:          ## Queue the two sample documents (handbook + HR salary review)
	$(PY) app/producer.py data/docs

watch:           ## Live view: queue, chunks and worker pods, refreshed every 2 s (Ctrl+C to stop)
	@while true; do \
	  q=$$($(KUBE) exec deploy/redis -- redis-cli llen ingest:queue 2>/dev/null); \
	  c=$$(curl -s localhost:9200/docs/_count | $(PY) -c "import sys,json; print(json.load(sys.stdin).get('count','-'))" 2>/dev/null); \
	  n=$$($(KUBE) get pods -l app=rag-worker --no-headers 2>/dev/null | grep -c Running); \
	  clear; printf "%s   queued: %-6s  chunks: %-8s  workers running: %s\n\n" "$$(date +%T)" "$$q" "$$c" "$$n"; \
	  $(KUBE) get pods -l app=rag-worker 2>/dev/null || true; \
	  sleep 2; \
	done

logs:            ## Follow every worker's log live, including pods KEDA starts later (uses stern)
	@command -v stern >/dev/null || { echo "stern not found: brew install stern"; exit 1; }
	stern --kubeconfig terraform/kubeconfig -l app=rag-worker --since 5s --template '{{.Message}}{{"\n"}}'

watch-raw:       ## The raw event stream (kubectl get pods -w): one line per pod state change
	$(KUBE) get pods -l app=rag-worker -w

wiki:            ## Queue N Wikipedia articles (default 10000); SKIP=2000 starts after the first 2000
	$(PY) app/load_wikipedia.py $(N) $(SKIP)

backup:          ## Save the index (chunks + vectors) and document hashes to backups/
	$(PY) app/backup.py save

restore:         ## Load backups/ into a fresh cluster after make up (no re-embedding)
	$(PY) app/backup.py load

ask:             ## Ask through the plain-Python query path: make ask U=hana Q="..."
	$(PY) app/query.py $(U) "$(Q)"

graph:           ## Ask through the LangGraph version: make graph U=alok Q="..."
	$(PY) app/graph.py $(U) "$(Q)"

draw:            ## Print the LangGraph graph as Mermaid
	$(PY) app/graph.py --draw

api-local:       ## Run the query API on the Mac (models load once): http://localhost:8000
	cd app && ../$(PY) -m uvicorn api:app --port 8000

api:             ## Open the in-cluster query API on http://localhost:8000 (Ctrl+C to stop)
	@$(KUBE) rollout status deploy/rag-api --timeout=600s
	@echo "Open http://localhost:8000  (curl example: make api-ask)"
	$(KUBE) port-forward svc/rag-api 8000:8000

api-ask:         ## Ask the running API with curl: make api-ask U=alok Q="..."
	@curl -s localhost:8000/ask -H 'Content-Type: application/json' \
	  -d '{"user": "$(U)", "question": "$(Q)"}' | $(PY) -m json.tool

api-logs:        ## Follow the API pod's logs
	$(KUBE) logs -f deploy/rag-api

evals:           ## Run the golden-set eval suite with the LLM judge
	$(PY) app/run_evals.py

cache-review:    ## Cache hit rates and the judged false-hit rate
	$(PY) app/cache_review.py

status:          ## Queue lengths and index size
	@$(KUBE) exec deploy/redis -- redis-cli llen ingest:queue | sed 's/^/queued:      /'
	@$(KUBE) exec deploy/redis -- redis-cli llen ingest:dead  | sed 's/^/dead letter: /'
	@curl -s localhost:9200/docs/_count; echo

down:            ## Destroy the cluster and everything in it
	cd terraform && terraform destroy -auto-approve

.PHONY: help setup up index ingest watch logs watch-raw wiki backup restore ask graph draw api-local api api-ask api-logs evals cache-review status down
