"""The query path as a long-running web service.

Models load once at startup and stay in memory, so each question costs only the
search, rerank and LLM time. Serves a question box at / and JSON at POST /ask.

Run on the Mac:   make api-local          (http://localhost:8000)
Run in kind:      make api                (port-forwards the in-cluster service)
"""
import time
from contextlib import asynccontextmanager

import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import query


@asynccontextmanager
async def lifespan(app):
    started = time.perf_counter()
    query.get_embedder()          # the 11 s + 5 s you saw per `make ask`, paid once here
    query.get_reranker()
    app.state.load_seconds = round(time.perf_counter() - started, 1)
    print(f"models loaded in {app.state.load_seconds}s, ready")
    yield


app = FastAPI(title="RAG 10M demo", lifespan=lifespan)


class Question(BaseModel):
    user: str = "hana"
    question: str
    use_cache: bool = True
    hyde: bool = False


@app.get("/healthz")
def healthz():
    return {"ok": True, "models_loaded_in_s": app.state.load_seconds}


@app.get("/users")
def users():
    return query.USERS


@app.post("/ask")
def ask(q: Question):            # plain def: FastAPI runs it in a thread, so the CPU work doesn't block
    if q.user not in query.USERS:
        raise HTTPException(400, f"unknown user {q.user!r}; try one of {sorted(query.USERS)}")
    if not q.question.strip():
        raise HTTPException(400, "question is empty")
    started, timings = time.perf_counter(), {}
    try:
        result = query.ask(q.question, q.user, use_hyde=q.hyde, use_cache=q.use_cache, timings=timings)
    except requests.RequestException as exc:
        raise HTTPException(502, f"could not reach the LLM at {query.OLLAMA_URL}: {exc}")
    return {
        "user": q.user,
        "groups": query.USERS[q.user],
        "cache": result["cache"],
        "rewritten": result["query"],
        "answer": result["answer"],
        "chunks": [{"n": i, "doc_id": c["doc_id"], "section": c["section"],
                    "rerank": round(c["rerank_score"], 2)}
                   for i, c in enumerate(result["chunks"], start=1)],
        "cited": sorted({s["marker"] for s in result.get("sources", [])}),
        "timings": {k: round(v, 2) for k, v in timings.items()},
        "total_s": round(time.perf_counter() - started, 2),
    }


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ask the docs</title>
<style>
:root{--bg:#f7f6f3;--card:#fff;--ink:#1f1e1c;--mute:#6b6a65;--line:#e4e2dc;--accent:#0f6e56;--accent-bg:#e1f5ee;--warn:#854f0b;--warn-bg:#faeeda}
@media (prefers-color-scheme:dark){:root{--bg:#1b1b19;--card:#252523;--ink:#ecebe6;--mute:#a3a29b;--line:#3a3a37;--accent:#5dcaa5;--accent-bg:#0f3a2e;--warn:#fac775;--warn-bg:#412402}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,-apple-system,sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 16px 48px}h1{font-size:22px;font-weight:600;margin:0 0 4px}
.sub{color:var(--mute);margin:0 0 20px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:16px}
textarea{width:100%;min-height:72px;font:inherit;color:inherit;background:transparent;border:1px solid var(--line);border-radius:8px;padding:10px;resize:vertical}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:12px}select,button{font:inherit;color:inherit;background:transparent;border:1px solid var(--line);border-radius:8px;padding:8px 12px}
button{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600;cursor:pointer}button:disabled{opacity:.5;cursor:wait}
label{color:var(--mute);font-size:14px}.pill{display:inline-block;border-radius:99px;padding:2px 10px;font-size:13px;font-weight:600;background:var(--accent-bg);color:var(--accent)}
.pill.miss{background:var(--warn-bg);color:var(--warn)}.answer{font-size:18px;margin:10px 0}.meta{color:var(--mute);font-size:14px}
table{width:100%;border-collapse:collapse;font-size:14px}td{padding:4px 6px;border-top:1px solid var(--line)}td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.bar{height:8px;background:var(--accent);border-radius:4px}.cited td{font-weight:600}.err{color:#c0392b}h2{font-size:15px;margin:0 0 8px;color:var(--mute);font-weight:600}
</style></head><body><main>
<h1>Ask the docs</h1><p class="sub">The RAG query path as a service: permission-filtered hybrid search, rerank, cited answers, cache.</p>
<div class="card">
<textarea id="q" placeholder="e.g. What is the pay rise this year?">What is the pay rise this year?</textarea>
<div class="row"><label>Ask as <select id="user"><option value="alok">alok (everyone)</option><option value="hana" selected>hana (everyone, hr)</option></select></label>
<label><input type="checkbox" id="nocache"> skip cache</label><label><input type="checkbox" id="hyde"> HyDE</label>
<button id="go">Ask</button><span id="status" class="meta"></span></div></div>
<div id="out"></div>
</main><script>
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
async function go(){
  const question = $("q").value.trim();
  if(!question){ $("status").textContent = "Type a question first"; return; }
  $("go").disabled = true; $("status").textContent = "Thinking… (the LLM runs on your CPU)";
  const t0 = performance.now();
  try{
    const r = await fetch("/ask",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({user:$("user").value,question,use_cache:!$("nocache").checked,hyde:$("hyde").checked})});
    const d = await r.json();
    if(!r.ok) throw new Error(d.detail || r.statusText);
    render(d);
    $("status").textContent = `${((performance.now()-t0)/1000).toFixed(1)} s`;
  }catch(e){ $("out").innerHTML = `<div class="card err">${esc(e.message)}</div>`; $("status").textContent = ""; }
  finally{ $("go").disabled = false; }
}
function render(d){
  const hit = d.cache === "exact" || d.cache === "semantic";
  const total = Object.values(d.timings).reduce((a,b)=>a+b,0) || 1;
  const rows = d.chunks.map(c => `<tr class="${d.cited.includes(c.n)?"cited":""}"><td>[${c.n}]</td><td>${esc(c.doc_id)} › ${esc(c.section)}</td><td class="num">rerank ${c.rerank.toFixed(2)}</td><td class="num">${d.cited.includes(c.n)?"cited":""}</td></tr>`).join("");
  const steps = Object.entries(d.timings).map(([k,v]) => `<tr><td>${esc(k)}</td><td class="num">${v.toFixed(2)} s</td><td style="width:45%"><div class="bar" style="width:${Math.max(1,v/total*100)}%"></div></td></tr>`).join("");
  $("out").innerHTML = `
  <div class="card"><span class="pill ${hit?"":"miss"}">cache: ${esc(d.cache)}</span>
    <span class="meta"> · ${esc(d.user)} ${esc(JSON.stringify(d.groups))} · rewritten: ${esc(d.rewritten)}</span>
    <p class="answer">${esc(d.answer)}</p></div>
  ${rows?`<div class="card"><h2>Context sent to the LLM</h2><table>${rows}</table></div>`:""}
  <div class="card"><h2>Time per step · ${d.total_s.toFixed(2)} s on the server</h2><table>${steps}</table></div>`;
}
$("go").onclick = go;
$("q").addEventListener("keydown", e => { if(e.key==="Enter" && (e.metaKey||e.ctrlKey)) go(); });
</script></body></html>"""
