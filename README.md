# RAG for 10 million documents — laptop demo

Code for the TechWithAlok series on designing RAG at scale.

- **Video 1, the design:** [How I'd Design RAG for 10M Documents](https://www.youtube.com/watch?v=Q29CdfLAbes)
- Videos 2–4 (build it, ask it, trust it) run this repo; each episode is tagged (`ep-02`, `ep-03`, …).

The production design from the video, running on a laptop for free: Terraform brings up a kind cluster with
OpenSearch, Redis and KEDA; ingestion workers scale from 0 to 6 on queue length; the query path does
permission-filtered hybrid search, RRF, reranking, cited answers and a semantic cache; an LLM judge runs the evals.
Everything runs locally — no cloud account, no API keys.

```text
app/            Python: ingestion, query path, LangGraph graph, cache, citations, judge, evals
terraform/      kind cluster + OpenSearch + KEDA + Redis + worker image + workers + KEDA scaler
k8s/            the same Redis / worker / scaler as plain manifests, if you'd rather kubectl apply
data/docs/      two fictional documents: everyone/ (staff handbook) and hr/ (salary review)
evals/          golden test set
Dockerfile      both images: --target worker (ingestion) and --target api (query API, both models built in);
                packages and models download once into Docker's build cache and are reused on rebuilds
Makefile        every step, in order: run `make help`
```

## Tested on

An Intel Mac (macOS, Docker Desktop, 32 GB): setup, `make up`, indexing, ingestion, the query path (plain Python
and LangGraph), permissions and the cache. Apple Silicon and Linux should work (`make setup` uses the unpinned
`requirements.txt` there) but haven't been run yet; issues and PRs welcome.

## Prerequisites (macOS)

```bash
brew install kind kubectl terraform ollama uv python@3.11
```

- Docker Desktop running, with **at least 8 GB of memory** (Settings › Resources). With 8 GB, run
  `make up` with `TF_VAR_max_workers=2`; 12 GB+ handles the default 6 workers.
- Ports **9200** and **6379** free on your Mac (stop any local Redis: `brew services stop redis`).
- Start Ollama (open the app, or `ollama serve`). On an Intel Mac it runs on the CPU, so each answer takes
  20–60 s; `LLM_MODEL=llama3.2:1b` in front of any command is quicker.

## Run it

```bash
make setup     # uv venv + Python packages (Intel Macs get a pinned set), pulls llama3.2 (~2 GB)
make up        # kind + OpenSearch + KEDA + Redis + workers; first run ~5–10 min
make index     # creates docs-v1 behind the "docs" alias
make ingest    # queues the two sample documents; KEDA starts a worker
```

The first query downloads the embedding and reranker models from Hugging Face (a few hundred MB, once).

### The demo moments

| Video | Command | What you'll see |
| --- | --- | --- |
| Build it | `make watch` in one terminal, `make wiki` in another | Workers scale 0 → 6 as the articles queue, then back to 0 |
| Build it | edit `data/docs/everyone/staff-handbook.md`, then `make ingest` | Only the changed document is re-indexed; the other is skipped |
| Ask it | `make ask U=alok` then `make ask U=hana` | Same pay-rise question: Alok gets “couldn’t find”, Hana gets 3.5% with a citation |
| Ask it | `make graph U=hana Q="How many days of annual leave do I get?"` | Each LangGraph node printed as it runs |
| Ask it | ask the same thing reworded, e.g. `Q="How much holiday do I get per year?"` | `cache: semantic`, no LLM call |
| Ask it | `make draw` | The graph as Mermaid, to paste into a slide |
| Trust it | `make evals` | Pass/fail per check: correct, refused, permissions, citations, grounded |
| Trust it | `make cache-review` | Hit rates; run some queries with `--shadow` first for a false-hit rate |

Flags for `app/query.py`: `--hyde` (search with a pretend answer), `--no-cache`, `--shadow` (cache hit still calls the
LLM and logs both answers for review).

### Keep your data between runs

Embedding thousands of Wikipedia articles on a laptop CPU takes a while, and `make down` deletes the index. Save it
once and load it back into any fresh cluster in a minute or two, with nothing re-embedded:

```bash
make backup                    # chunks + vectors + document hashes -> backups/ (kept out of git)
make down && make up           # a brand-new cluster
make restore                   # instead of make index + make wiki
make wiki N=100 SKIP=2000      # queue only 100 new articles on top: a quick KEDA scale-up
```

### Embed lots of articles on a free GPU

`notebooks/embed_wikipedia.ipynb` runs on Kaggle or Colab (free T4 GPU). It embeds N Wikipedia articles exactly as the
workers would and writes `docs.jsonl.gz` + `doc_hashes.json`. Put them in `backups/` and run `make restore`; then
`make wiki N=100 SKIP=<N>` adds only new articles. 50,000 articles is roughly 200,000 chunks: OpenSearch gets a 2 GB
heap for that, so give Docker Desktop 12 GB.

### The query API and question page

`app/api.py` serves the same query path as a FastAPI service. Models load once at startup, so each question costs
only search, rerank and the LLM. It has a question box at `/` and JSON at `POST /ask`.

```bash
make api-local          # on the Mac, quickest to try: http://localhost:8000
make api                # the copy running in kind (deployed by make up), port-forwarded to :8000
make api-ask U=alok Q="What is the pay rise this year?"     # curl against either
```

In kind, the API reaches Ollama on your Mac at `host.docker.internal:11434`.

### Zero-downtime re-index

```bash
.venv/bin/python app/create_index.py v2 --no-switch    # build docs-v2 beside docs-v1
# re-ingest into v2: set WRITE_INDEX=docs-v2 on the workers, then re-queue everything
.venv/bin/python app/create_index.py v2                # move the "docs" alias to v2 in one call
```

## Tear down

```bash
make down
```

## If something goes wrong

- **`make up` stops on the Kubernetes or Helm provider** — the Makefile already creates the cluster first, then the
  rest. Run `make up` again; it carries on from where it stopped.
- **`localhost:9200` never answers** — OpenSearch can take a few minutes on the first start. Check with
  `kubectl --kubeconfig terraform/kubeconfig get pods`. If the pod is running but the port isn't, the chart may have
  ignored the NodePort: `kubectl --kubeconfig terraform/kubeconfig port-forward svc/opensearch-cluster-master 9200:9200`.
- **Workers in `CrashLoopBackOff` or `OOMKilled`** — give Docker Desktop more memory, or `TF_VAR_max_workers=2 make up`.
- **Worker image changes not picked up** — `make up` rebuilds and reloads it whenever the app files it runs or the
  `Dockerfile` change.
- **Image builds download torch and the models again** — they're kept in Docker's build cache, which
  `docker builder prune` or Docker Desktop's *Clean / Purge data* empties. The next build fills it again, once.
- **`make ask` says it couldn't find something that is there** — the reranker cut-off `min_score` (0.1) may be too
  strict for your data; lower it in `app/query.py`.
- **Dead letters** — documents that failed to parse sit in the `ingest:dead` list: `make status` shows the count.

- **"Failed to load MLX dynamic library" from Ollama** — a harmless warning on Intel Macs (MLX is for Apple
  Silicon); Ollama falls back to its standard engine on the CPU.
- **`ollama serve` says "address already in use"** — the Ollama app is already serving on port 11434; nothing to do.
- **"failed to detect containerd snapshotter" while loading the worker image** — happens with `kind load` when the
  kind CLI is older than the node image. This repo imports images with `docker save | ctr import` instead, so
  you shouldn't see it; if you do, pull the latest `terraform/apps.tf` (and `brew upgrade kind` does no harm).
- **`make setup` fails with "pyarrow requires NumPy 2.0" on an Intel Mac** — you have an old
  `requirements-intel-mac.txt`; pull the latest and run `make setup` again.
- **zsh: "unknown file attribute" when pasting commands with `#` comments** — paste without the comments, or run
  `setopt interactivecomments`.

Your `~/.kube/config` is never touched: the cluster's kubeconfig lives at `terraform/kubeconfig`.

## Licence

MIT, see [LICENSE](LICENSE). The two documents in `data/docs/` are fictional.
