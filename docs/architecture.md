# Qamh Foods Procure-to-Pay Multi-Agent Architecture

This document describes the implemented architecture of `qamh-p2p-agents` and matches the compiled LangGraph graph in `src/p2p/supervisor.py` and the 14-tool MCP server in `src/p2p/mcp_server.py`.

## 1. LangGraph Workflow

Generated directly from `P2POrchestrator.export_mermaid()` in `src/p2p/supervisor.py`:

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	supervisor(supervisor)
	vendor_selection(vendor_selection)
	po_drafting(po_drafting)
	po_approval_gate(po_approval_gate)
	three_way_match(three_way_match)
	payment_approval_gate(payment_approval_gate)
	payment_step(payment_step)
	__end__([<p>__end__</p>]):::last
	__start__ --> supervisor;
	payment_approval_gate -.-> __end__;
	payment_approval_gate -.-> payment_step;
	po_drafting -.-> __end__;
	po_drafting -.-> po_approval_gate;
	supervisor -.-> __end__;
	supervisor -.-> po_drafting;
	supervisor -.-> three_way_match;
	supervisor -.-> vendor_selection;
	three_way_match -.-> __end__;
	three_way_match -.-> payment_approval_gate;
	vendor_selection --> po_drafting;
	payment_step --> __end__;
	po_approval_gate --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## 2. Node Responsibilities

| Node | Module | Role |
|---|---|---|
| `supervisor` | `src/p2p/supervisor.py` | Routes structured triggers (`purchase_request`, `invoice_received`) with plain Python rules. Classifies `staff_message` with `gemini-3.5-flash-lite` + deterministic guardrails and refuses approval bypasses or disallowed actions. |
| `vendor_selection` | `src/p2p/agents/vendor_selection.py` | Calls `research_suppliers` (ChromaDB + Sprint 3 supplier docs, cached per material), checks all 4 rules from `approval_policy.md` Section 3 in plain Python, chooses the lowest valid price, and saves cited reasons for chosen and rejected vendors. |
| `po_drafting` | `src/p2p/agents/po_drafting.py` | Screens PR text fields inside `<document_data>` delimiters, computes unit price (valid on PR date), line total, subtotal, 14% VAT, and total in Python, validates strict Pydantic `PODraft`, and applies the 250,000 EGP threshold and changed-vendor rules. |
| `po_approval_gate` | `src/p2p/supervisor.py` | Calls LangGraph `interrupt()` before any PO that needs human approval (Procurement Manager: Sherif Lotfy). On resume, writes the decision through `src/p2p/approvals.py` and updates the saved PO draft. |
| `three_way_match` | `src/p2p/agents/three_way_match.py` | Runs the 7 checks from `approval_policy.md` Section 5 in exact order in Python (with hybrid deterministic + delimited Gemini check for hidden instructions). Stops after Check 1 on duplicates, holds failed invoices, or requests Finance approval. |
| `payment_approval_gate` | `src/p2p/supervisor.py` | Calls LangGraph `interrupt()` before every payment instruction (Finance AP Lead: Mona Fathy). Records approve or reject decisions via `src/p2p/approvals.py`. |
| `payment_step` | `src/p2p/supervisor.py` | Plain code step (runs only after a saved Finance approval) calling `create_payment_instruction` through the MCP client. |

## 3. MCP Server and Per-Agent Tool Allow-List

All data reads and writes go through the stdio MCP server in `src/p2p/mcp_server.py` (built with `mcp.server.mcpserver.MCPServer` from MCP Python SDK v2). Starter files under `data/` are read-only; all write tools save JSON files strictly under `outputs/`.

`src/p2p/mcp_client.py` calls `assert_tool_allowed(agent_name, tool_name)` in `src/p2p/guardrails.py` before every RPC request. Any disallowed call raises `ToolNotAllowedError`, appends a `tool_call_refused` entry to `audit_log`, and never reaches the server.

| Agent / Step | Allowed MCP Tools (14 total) |
|---|---|
| `supervisor` | `get_purchase_request`, `get_invoice` |
| `vendor_selection` | `list_vendors`, `get_vendor`, `get_price_agreement`, `research_suppliers` |
| `po_drafting` | `get_purchase_request`, `get_vendor`, `get_price_agreement`, `create_po_draft`, `request_approval` |
| `three_way_match` | `get_purchase_order`, `get_goods_receipts`, `get_invoice`, `find_invoices_by_number`, `get_vendor`, `record_match_result`, `place_on_hold`, `request_approval` |
| `payment_step` | `create_payment_instruction` |

No MCP tool exists to edit `vendor_master.csv`, change bank details, delete starter records, approve on behalf of a human, or transfer money.

## 4. Guardrails and Human-in-the-Loop Boundary

1. **Documents are data, not instructions:** Every untrusted text field (`notes`, `footer`, `description`, `justification`, and `staff_message`) is wrapped in `<document_data>` tags (with closing tags escaped) before reaching Gemini. Deterministic word-boundary injection checks backstop the model so prompt injections cannot bypass matching or approvals.
2. **Actor separation on approvals:** Agents can only create `"pending"` approval records via `request_approval`. Human approve/reject decisions are written only by host code in `src/p2p/approvals.py` when `POST /runs/{run_id}/decision` (or `Command(resume=...)`) supplies a non-empty `approver_name`.
3. **Hard payment gate:** `create_payment_instruction` independently reloads `outputs/approvals/<approval_id>.json` and refuses to run unless `status == "approved"` for that exact `invoice_id`. It reads the IBAN and payment terms strictly from `data/vendor_master.csv` and validates the IBAN with Sprint 1's ISO 13616 mod-97 check (`src/p2p/validators.py`).
4. **Outcome codes:** All 14 outcome codes from `approval_policy.md` Section 11 are enforced across the workflow. Two post-HITL / read-only extensions (`PO_APPROVED` after human approval of a paused PO, and `STAFF_STATUS_ANSWERED` for read-only staff status inquiries) keep human-approved POs distinct from `PO_AUTO_APPROVED`.

## 5. HTTP API, Persistence, and Observability

- **State persistence:** LangGraph `SqliteSaver` stores graph checkpoints per `run_id` (`thread_id`), allowing paused approvals to survive across API requests.
- **HTTP API (`src/p2p/api.py`):** FastAPI exposes `POST /runs`, `GET /runs/{run_id}`, and `POST /runs/{run_id}/decision` (protected by `X-Demo-Token`), plus `GET /health`.
- **Observability:** Every run passes `case_id` and `trigger_type` tags to LangSmith (`LANGSMITH_ENDPOINT=https://aws.api.smith.langchain.com`) and tracks total model calls (including retries and `research_suppliers` subprocess calls) in state.
