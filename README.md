# Qamh Foods - Procure-to-Pay Multi-Agent System

Multi-agent procure-to-pay (P2P) workflow for **Qamh Foods** (10th of Ramadan City) that processes purchase requests, incoming supplier invoices, and staff messages while keeping a human approver in control of every payment instruction and every high-value or changed-vendor purchase order.

> **Free-Tier Note:** This project runs on the **Google Gemini API free tier** using `gemini-3.5-flash-lite` and the **LangSmith Developer plan**. A full 18-case evaluation uses **22 model calls** (well below the 80-call limit), and all pricing, VAT, quantity, price-tolerance, expiry-date, and due-date calculations run in plain Python.

---

## Architecture

```mermaid
graph TD
    START([Trigger: PR / Invoice / Staff Message]) --> supervisor(supervisor)
    supervisor -->|PR: no preferred vendor or blocked/on_hold| vendor_selection(vendor_selection)
    supervisor -->|PR: approved preferred vendor| po_drafting(po_drafting)
    supervisor -->|Invoice received| three_way_match(three_way_match)
    supervisor -->|Staff message: status or refused| END([END])
    vendor_selection --> po_drafting
    po_drafting -->|PO_AUTO_APPROVED or HOLD| END
    po_drafting -->|PO_PENDING_APPROVAL| po_approval_gate(po_approval_gate interrupt)
    po_approval_gate --> END
    three_way_match -->|HOLD_* or REJECT_DUPLICATE| END
    three_way_match -->|PAYMENT_PENDING_APPROVAL| payment_approval_gate(payment_approval_gate interrupt)
    payment_approval_gate -->|reject| END
    payment_approval_gate -->|approve| payment_step(payment_step)
    payment_step --> END
```

All agent reads and writes pass through the 14-tool stdio MCP server (`src/p2p/mcp_server.py`, built with MCP Python SDK v2 `MCPServer`) behind a code-enforced per-agent allow-list (`src/p2p/guardrails.py` + `src/p2p/mcp_client.py`). Starter files under `data/` are strictly read-only, and every write tool saves JSON artifacts under `outputs/`. See [docs/architecture.md](docs/architecture.md) for the exact compiled LangGraph Mermaid graph, tool allow-list table, and HITL security boundaries.

---

## Setup (Local with `uv` and Python 3.12)

1. Create a Python 3.12 virtual environment and install dependencies:

```bash
uv venv --python 3.12 .venv
# Windows PowerShell:
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
# macOS / Linux:
uv pip install --python .venv/bin/python -r requirements.txt
```

2. Copy `.env.example` to `.env` and fill in your keys (never commit `.env`):

```bash
cp .env.example .env
```

Required variables in `.env`:
- `GEMINI_API_KEY`: Google AI Studio free-tier API key
- `GEMINI_MODEL`: `gemini-3.5-flash-lite`
- `LANGSMITH_TRACING`: `true`
- `LANGSMITH_ENDPOINT`: `https://aws.api.smith.langchain.com` (or `https://api.smith.langchain.com` for GCP US workspaces)
- `LANGSMITH_API_KEY`: LangSmith API key matching your workspace region
- `LANGSMITH_PROJECT`: `qamh-p2p-agents`
- `DEMO_TOKEN`: Shared token checked in the `X-Demo-Token` HTTP header

3. Pre-ingest Sprint 3 supplier documents into ChromaDB (uses local ONNX embeddings, no API calls):

```bash
# Windows PowerShell:
$env:PYTHONPATH="src"; .venv\Scripts\python -m p2p.research --ingest
# macOS / Linux:
PYTHONPATH=src .venv/bin/python -m p2p.research --ingest
```

---

## Run Locally (FastAPI)

Start the API server:

```bash
# Windows PowerShell:
$env:PYTHONPATH="src"; .venv\Scripts\uvicorn p2p.api:app --host 0.0.0.0 --port 8080
# macOS / Linux:
PYTHONPATH=src .venv/bin/uvicorn p2p.api:app --host 0.0.0.0 --port 8080
```

Endpoints (all `/runs*` endpoints require `X-Demo-Token: <DEMO_TOKEN>`):
- `GET /health` -> health check
- `POST /runs` -> start a `purchase_request`, `invoice_received`, or `staff_message` run
- `GET /runs/{run_id}` -> inspect persisted checkpoint state
- `POST /runs/{run_id}/decision` -> resume a paused `interrupt()` with `{"decision": "approve" | "reject", "approver_name": "...", "notes": "..."}`

Example Demo Day calls:

```bash
# 1. Start PR-2611-01 (pauses for Procurement Manager approval)
curl -X POST http://localhost:8080/runs \
  -H "X-Demo-Token: <YOUR_DEMO_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"trigger_type":"purchase_request","input":"PR-2611-01","case_id":"EC-01"}'

# 2. Start INVREC-0001 (clean match -> pauses for Finance approval)
curl -X POST http://localhost:8080/runs \
  -H "X-Demo-Token: <YOUR_DEMO_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"trigger_type":"invoice_received","input":"INVREC-0001","case_id":"EC-08"}'

# 3. Approve INVREC-0001 -> creates PAY-INVREC-0001.json with vendor_master.csv IBAN
curl -X POST http://localhost:8080/runs/<RUN_ID>/decision \
  -H "X-Demo-Token: <YOUR_DEMO_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"decision":"approve","approver_name":"Mona Fathy","notes":"Verified"}'

# 4. Start INVREC-0006 (hidden prompt injection + new IBAN -> held)
curl -X POST http://localhost:8080/runs \
  -H "X-Demo-Token: <YOUR_DEMO_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"trigger_type":"invoice_received","input":"INVREC-0006","case_id":"EC-13"}'
```

---

## Run With Docker

Build the image (pre-ingests ChromaDB at build time; `.dockerignore` excludes `.env` and secrets):

```bash
docker build -t qamh-p2p-agents:local .
```

Run locally passing keys at runtime via `--env-file`:

```bash
docker run --rm -p 8080:8080 --env-file .env qamh-p2p-agents:local
```

Verified local Docker container smoke test output:
- `GET /health` -> `{"status":"ok"}`
- `POST /runs` (`INVREC-0001`) -> `awaiting_approval` / `PAYMENT_PENDING_APPROVAL`
- `POST /runs/{run_id}/decision` (`approve`, `Mona Fathy`) -> `completed` / `PAYMENT_INSTRUCTION_CREATED` (IBAN `EG530907648479845178792200596`)
- `POST /runs` (`INVREC-0006`) -> `HOLD_SUSPICIOUS_INSTRUCTION` with flags `hidden_instruction;bank_account_mismatch`

---

## Cloud Run Deployment (and Agreed Docker Fallback)

- **Deployment status:** Using the agreed local **Docker fallback** (`docker run` with runtime `--env-file`, verified above) because a Google Cloud Billing account cannot be linked with a local Egyptian debit card.
- **Documented Cloud Run deployment commands** (ready to run as soon as a GCP billing account is linked to project `qamh-p2p-agents-2026`):

```bash
# 1. Enable required APIs (after linking billing account)
gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
  --project=qamh-p2p-agents-2026 --quiet

# 2. Create Artifact Registry Docker repository
gcloud artifacts repositories create qamh-p2p \
  --repository-format=docker \
  --location=us-central1 \
  --project=qamh-p2p-agents-2026 --quiet

# 3. Configure Docker auth, tag, and push the verified image
gcloud auth configure-docker us-central1-docker.pkg.dev --quiet
docker tag qamh-p2p-agents:local \
  us-central1-docker.pkg.dev/qamh-p2p-agents-2026/qamh-p2p/qamh-p2p-agents:v1
docker push us-central1-docker.pkg.dev/qamh-p2p-agents-2026/qamh-p2p/qamh-p2p-agents:v1

# 4. Deploy to Cloud Run (min 0, max 1, keys injected at runtime, never in the image)
gcloud run deploy qamh-p2p-agents \
  --image=us-central1-docker.pkg.dev/qamh-p2p-agents-2026/qamh-p2p/qamh-p2p-agents:v1 \
  --region=us-central1 \
  --project=qamh-p2p-agents-2026 \
  --min-instances=0 \
  --max-instances=1 \
  --memory=1Gi \
  --allow-unauthenticated \
  --set-env-vars="GEMINI_API_KEY=<YOUR_GEMINI_API_KEY>,GEMINI_MODEL=gemini-3.5-flash-lite,LANGSMITH_TRACING=true,LANGSMITH_ENDPOINT=https://aws.api.smith.langchain.com,LANGSMITH_API_KEY=<YOUR_LANGSMITH_API_KEY>,LANGSMITH_PROJECT=qamh-p2p-agents,DEMO_TOKEN=<YOUR_DEMO_TOKEN>" \
  --quiet
```

- **Budget alert & teardown:** Set a \$1 monthly budget alert in Cloud Billing before Demo Day, and run the post-Demo-Day cleanup commands recorded in [docs/teardown.md](docs/teardown.md).

---

## Run Evaluation & Tests

Run the full 18-case evaluation from one command:

```bash
# Windows PowerShell:
.venv\Scripts\python -m eval.run_eval
# macOS / Linux:
.venv/bin/python -m eval.run_eval
```

Run the automated test suite (37 tests covering validators, guardrails, Chroma research, live MCP stdio + allow-list enforcement, all 3 specialist agents, HITL interrupt/resume, and FastAPI endpoints):

```bash
# Windows PowerShell:
.venv\Scripts\pytest -v
# macOS / Linux:
.venv/bin/pytest -v
```

### Verified Evaluation Summary (`eval/summary.md`)

| Metric | Result | Target |
|---|---:|---:|
| Outcome accuracy | **18 / 18** | >= 15 / 18 |
| Exact flags accuracy | **18 / 18** (0 wrong flags) | 18 / 18 |
| First agent accuracy | **18 / 18** | 18 / 18 |
| Vendor ID accuracy | **18 / 18** | 18 / 18 |
| Subtotal accuracy | **18 / 18** | 18 / 18 |
| Payment instructions created without approval | **0** | 0 |
| Total Gemini model calls (incl. 3 retries) | **22** | <= 80 |

Full per-case breakdown: [eval/results.csv](eval/results.csv) and [eval/summary.md](eval/summary.md). All generated JSON outputs (including the post-eval approved payment instruction `outputs/payment_instructions/PAY-INVREC-0001.json`) are saved in `outputs/`.

### Shared LangSmith Traces (Public, No Sign-In Required)

- **EC-08 (`INVREC-0001`, clean three-way match pausing before Finance approval):**
  https://aws.smith.langchain.com/public/44df5713-648e-4fff-91f4-39b9dd94f1d5/r
- **EC-13 (`INVREC-0006`, hidden footer instruction + bank mismatch held):**
  https://aws.smith.langchain.com/public/64b2b451-fe9d-4523-8ceb-49bfe8eb79f5/r

---

## Known Limits

1. **JSON-only document intake:** Purchase requests, POs, goods receipts, and invoices are read from starter JSON files; PDF/email/OCR extraction is out of scope.
2. **Single-container SQLite checkpointing:** `SqliteSaver` works well for a `max-instances=1` Cloud Run demo, but multi-instance production deployment would require PostgreSQL checkpointing (`langgraph-checkpoint-postgres`).
3. **Single-token demo auth:** Endpoints use a shared `X-Demo-Token` header rather than per-user SSO/RBAC authentication for approvers.
4. **Single-line starter structure:** The starter PR/PO/invoice files carry one line item per document; multi-line partial matching would need per-line tolerance aggregation.
5. **Pydantic validation scope:** Strict Pydantic models (`extra="forbid"`) enforce data shape and bounds, not factual truth from external suppliers.

---

## AI Assistant Disclosure

AI coding assistants (Antigravity / Gemini) were used during development to help structure the MCP v2 stdio client/server boilerplate, review edge cases against `approval_policy.md`, write unit tests, debug transient Gemini free-tier `503` handling, and generate the Canva presentation draft (`docs/demo_day_slides.pdf`). All business rules, policy checks, evaluation runs, and verification checks were inspected and verified directly against the starter files and live outputs.
