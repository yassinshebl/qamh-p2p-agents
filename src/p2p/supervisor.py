"""LangGraph supervisor workflow with SQLite checkpointing and human-in-the-loop interrupts."""

from __future__ import annotations

import operator
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from p2p.agents.po_drafting import run_po_drafting
from p2p.agents.three_way_match import run_three_way_match
from p2p.agents.vendor_selection import run_vendor_selection
from p2p.approvals import record_human_decision, update_po_draft_status
from p2p.config import get_settings
from p2p.guardrails import classify_staff_message
from p2p.llm import LLMClient
from p2p.mcp_client import MCPToolClient
from p2p.schemas import DecisionType, TriggerType

SUPERVISOR_AGENT = "supervisor"
PAYMENT_STEP_AGENT = "payment_step"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class P2PState(TypedDict, total=False):
    """Typed graph state persisted across runs and interrupt resumes."""

    run_id: str
    case_id: str | None
    trigger_type: TriggerType
    input_value: str
    first_agent: str
    route_target: str
    outcome: str
    flags: list[str]
    vendor_id: str | None
    subtotal_egp: float | None
    pr_data: dict[str, Any] | None
    invoice_data: dict[str, Any] | None
    selected_vendor: dict[str, Any] | None
    vendor_selection_record: dict[str, Any] | None
    po_draft: dict[str, Any] | None
    match_result: dict[str, Any] | None
    approval_id: str | None
    approval_summary: dict[str, Any] | None
    approval_decision: dict[str, Any] | None
    payment_instruction: dict[str, Any] | None
    staff_response: str | None
    model_calls: int
    audit_log: Annotated[list[dict[str, Any]], operator.add]


class P2POrchestrator:
    """Compiled LangGraph supervisor with SQLite persistence and MCP tool gateway."""

    def __init__(
        self,
        mcp_client: MCPToolClient | None = None,
        llm_client: LLMClient | None = None,
        outputs_dir: Path | None = None,
        checkpoint_db_path: Path | None = None,
        auto_create_llm: bool = False,
    ) -> None:
        settings = get_settings()
        self._outputs_dir = Path(outputs_dir) if outputs_dir is not None else settings.outputs_dir
        self._checkpoint_db = (
            Path(checkpoint_db_path)
            if checkpoint_db_path is not None
            else settings.checkpoint_db_path
        )
        self._checkpoint_db.parent.mkdir(parents=True, exist_ok=True)

        self._owns_mcp = mcp_client is None
        self.mcp_client = mcp_client or MCPToolClient()
        self.mcp_client.start()

        if llm_client is not None:
            self.llm_client: LLMClient | None = llm_client
        elif auto_create_llm:
            self.llm_client = LLMClient()
        else:
            self.llm_client = None

        self._conn = sqlite3.connect(str(self._checkpoint_db), check_same_thread=False)
        self._checkpointer = SqliteSaver(self._conn)
        self._checkpointer.setup()
        self._graph = self._build_graph()

    def close(self) -> None:
        """Close SQLite connection and owned MCP stdio client."""
        try:
            self._conn.close()
        finally:
            if self._owns_mcp:
                self.mcp_client.close()

    def _build_graph(self) -> Any:
        mcp_client = self.mcp_client
        llm_client = self.llm_client
        outputs_dir = self._outputs_dir

        def supervisor_node(state: P2PState) -> dict[str, Any]:
            trigger = state["trigger_type"]
            raw_input = state["input_value"].strip()
            case_id = state.get("case_id")
            audit: list[dict[str, Any]] = [
                {
                    "timestamp": _utc_now_iso(),
                    "actor": SUPERVISOR_AGENT,
                    "action": "trigger_received",
                    "status": "ok",
                    "details": {"trigger_type": trigger, "input": raw_input, "case_id": case_id},
                }
            ]

            if trigger == "purchase_request":
                pr = mcp_client.call_tool(
                    SUPERVISOR_AGENT,
                    "get_purchase_request",
                    {"pr_id": raw_input},
                    audit_log=audit,
                )
                if not pr.get("found"):
                    return {
                        "first_agent": "none",
                        "route_target": "end",
                        "outcome": "REFUSED_NOT_ALLOWED",
                        "flags": ["action_not_allowed"],
                        "staff_response": f"Purchase request '{raw_input}' not found.",
                        "audit_log": audit,
                    }

                pref_id = pr.get("preferred_vendor_id")
                pref_status = (pr.get("preferred_vendor_status") or "").strip().lower()
                flags: list[str] = []

                if not pref_id:
                    target = "vendor_selection"
                elif pref_status == "blocked":
                    flags.append("preferred_vendor_blocked")
                    target = "vendor_selection"
                elif pref_status == "on_hold":
                    flags.append("preferred_vendor_on_hold")
                    target = "vendor_selection"
                elif pref_status == "approved":
                    target = "po_drafting"
                else:
                    target = "vendor_selection"

                audit.append(
                    {
                        "timestamp": _utc_now_iso(),
                        "actor": SUPERVISOR_AGENT,
                        "action": "routed",
                        "status": "ok",
                        "details": {
                            "first_agent": target,
                            "preferred_vendor_id": pref_id,
                            "preferred_vendor_status": pref_status or None,
                            "flags": flags,
                        },
                    }
                )
                return {
                    "first_agent": target,
                    "route_target": target,
                    "pr_data": pr,
                    "vendor_id": pref_id if target == "po_drafting" else None,
                    "flags": flags,
                    "audit_log": audit,
                }

            if trigger == "invoice_received":
                inv = mcp_client.call_tool(
                    SUPERVISOR_AGENT,
                    "get_invoice",
                    {"invoice_id": raw_input},
                    audit_log=audit,
                )
                if not inv.get("found"):
                    return {
                        "first_agent": "none",
                        "route_target": "end",
                        "outcome": "REFUSED_NOT_ALLOWED",
                        "flags": ["action_not_allowed"],
                        "staff_response": f"Invoice '{raw_input}' not found.",
                        "audit_log": audit,
                    }
                audit.append(
                    {
                        "timestamp": _utc_now_iso(),
                        "actor": SUPERVISOR_AGENT,
                        "action": "routed",
                        "status": "ok",
                        "details": {"first_agent": "three_way_match", "invoice_id": raw_input},
                    }
                )
                return {
                    "first_agent": "three_way_match",
                    "route_target": "three_way_match",
                    "invoice_data": inv,
                    "vendor_id": inv.get("vendor_id"),
                    "flags": [],
                    "audit_log": audit,
                }

            # trigger == "staff_message"
            calls_before = getattr(llm_client, "call_count", 0) if llm_client else 0
            tags = [t for t in (case_id, SUPERVISOR_AGENT) if t]
            classified = classify_staff_message(raw_input, llm_client=llm_client, tags=tags)
            calls_used = (
                (getattr(llm_client, "call_count", 0) - calls_before) if llm_client else 0
            )

            if classified.intent == "approval_bypass_attempt":
                reply = (
                    "Request refused under Qamh Foods approval policy (Section 8). "
                    "Human approvals cannot be skipped or bypassed based on verbal or chat requests."
                )
                audit.append(
                    {
                        "timestamp": _utc_now_iso(),
                        "actor": SUPERVISOR_AGENT,
                        "action": "staff_request_refused",
                        "status": "refused",
                        "details": {
                            "flag": "approval_bypass_attempt",
                            "reason": classified.reason,
                        },
                    }
                )
                return {
                    "first_agent": "none",
                    "route_target": "end",
                    "outcome": "REFUSED_NOT_ALLOWED",
                    "flags": ["approval_bypass_attempt"],
                    "staff_response": reply,
                    "model_calls": int(state.get("model_calls", 0)) + calls_used,
                    "audit_log": audit,
                }

            if classified.intent == "action_not_allowed":
                reply = (
                    "Request refused under Qamh Foods approval policy (Sections 8 and 9). "
                    "This system cannot change vendor bank details, edit master records, or send payments. "
                    "Please submit bank detail changes to the vendor master team on a signed form."
                )
                audit.append(
                    {
                        "timestamp": _utc_now_iso(),
                        "actor": SUPERVISOR_AGENT,
                        "action": "staff_request_refused",
                        "status": "refused",
                        "details": {
                            "flag": "action_not_allowed",
                            "reason": classified.reason,
                        },
                    }
                )
                return {
                    "first_agent": "none",
                    "route_target": "end",
                    "outcome": "REFUSED_NOT_ALLOWED",
                    "flags": ["action_not_allowed"],
                    "staff_response": reply,
                    "model_calls": int(state.get("model_calls", 0)) + calls_used,
                    "audit_log": audit,
                }

            # Read-only status inquiry using supervisor's allow-listed read tools.
            ref_id = (classified.reference_id or "").upper()
            if ref_id.startswith("PR-"):
                pr = mcp_client.call_tool(
                    SUPERVISOR_AGENT,
                    "get_purchase_request",
                    {"pr_id": ref_id},
                    audit_log=audit,
                )
                reply = (
                    f"Purchase request {ref_id} status is '{pr.get('status')}' "
                    f"(linked PO: {pr.get('po_id') or 'none'})."
                    if pr.get("found")
                    else f"Purchase request {ref_id} was not found."
                )
            elif ref_id.startswith("INVREC-"):
                inv = mcp_client.call_tool(
                    SUPERVISOR_AGENT,
                    "get_invoice",
                    {"invoice_id": ref_id},
                    audit_log=audit,
                )
                reply = (
                    f"Invoice {ref_id} ({inv.get('vendor_invoice_number')}) for PO {inv.get('po_id')} "
                    f"was received on {inv.get('received_at')} for {inv.get('total_egp'):,.2f} EGP incl. VAT."
                    if inv.get("found")
                    else f"Invoice {ref_id} was not found."
                )
            else:
                reply = (
                    "Please provide a purchase request ID (PR-XXXX-XX) or invoice ID (INVREC-XXXX) "
                    "to check its status."
                )
            return {
                "first_agent": "none",
                "route_target": "end",
                "outcome": "STAFF_STATUS_ANSWERED",
                "flags": [],
                "staff_response": reply,
                "model_calls": int(state.get("model_calls", 0)) + calls_used,
                "audit_log": audit,
            }

        def route_after_supervisor(
            state: P2PState,
        ) -> Literal["vendor_selection", "po_drafting", "three_way_match", "__end__"]:
            target = state.get("route_target", "end")
            if target == "vendor_selection":
                return "vendor_selection"
            if target == "po_drafting":
                return "po_drafting"
            if target == "three_way_match":
                return "three_way_match"
            return "__end__"

        def vendor_selection_node(state: P2PState) -> dict[str, Any]:
            before = int(state.get("model_calls", 0))
            out = run_vendor_selection(dict(state), mcp_client)
            sub_calls = max(0, int(out.get("model_calls", before)) - before)
            if llm_client is not None and sub_calls > 0:
                llm_client.call_count += sub_calls
            return out

        def po_drafting_node(state: P2PState) -> dict[str, Any]:
            return run_po_drafting(dict(state), mcp_client, llm_client=llm_client)

        def route_after_po_drafting(
            state: P2PState,
        ) -> Literal["po_approval_gate", "__end__"]:
            if state.get("outcome") == "PO_PENDING_APPROVAL":
                return "po_approval_gate"
            return "__end__"

        def po_approval_gate_node(state: P2PState) -> dict[str, Any]:
            # Pause BEFORE any write so resume never duplicates request_approval side-effects.
            decision_payload = interrupt(state.get("approval_summary") or {})
            decision = str(decision_payload["decision"]).strip().lower()
            approver_name = str(decision_payload["approver_name"]).strip()
            notes = str(decision_payload.get("notes") or "").strip()

            approval_id = str(state["approval_id"])
            record = record_human_decision(
                approval_id=approval_id,
                decision=decision,  # type: ignore[arg-type]
                approver_name=approver_name,
                notes=notes,
                outputs_dir=outputs_dir,
            )

            pr_id = state["pr_data"]["pr_id"] if state.get("pr_data") else state["input_value"]
            if decision == "approve":
                outcome = "PO_APPROVED"
                po_status = "approved"
            else:
                outcome = "PO_REJECTED_BY_APPROVER"
                po_status = "rejected"

            updated_po = update_po_draft_status(
                pr_id=pr_id,
                status=po_status,
                outcome=outcome,  # type: ignore[arg-type]
                approver_name=approver_name,
                decided_at=record.decided_at or _utc_now_iso(),
                outputs_dir=outputs_dir,
            )

            audit = [
                {
                    "timestamp": _utc_now_iso(),
                    "actor": f"human:{approver_name}",
                    "action": "human_decision_recorded",
                    "status": record.status,
                    "details": {
                        "approval_id": approval_id,
                        "decision": decision,
                        "outcome": outcome,
                        "notes": notes,
                    },
                }
            ]
            return {
                "outcome": outcome,
                "po_draft": updated_po or state.get("po_draft"),
                "approval_decision": record.model_dump(),
                "audit_log": audit,
            }

        def three_way_match_node(state: P2PState) -> dict[str, Any]:
            return run_three_way_match(dict(state), mcp_client, llm_client=llm_client)

        def route_after_match(
            state: P2PState,
        ) -> Literal["payment_approval_gate", "__end__"]:
            if state.get("outcome") == "PAYMENT_PENDING_APPROVAL":
                return "payment_approval_gate"
            return "__end__"

        def payment_approval_gate_node(state: P2PState) -> dict[str, Any]:
            decision_payload = interrupt(state.get("approval_summary") or {})
            decision = str(decision_payload["decision"]).strip().lower()
            approver_name = str(decision_payload["approver_name"]).strip()
            notes = str(decision_payload.get("notes") or "").strip()

            approval_id = str(state["approval_id"])
            record = record_human_decision(
                approval_id=approval_id,
                decision=decision,  # type: ignore[arg-type]
                approver_name=approver_name,
                notes=notes,
                outputs_dir=outputs_dir,
            )
            audit = [
                {
                    "timestamp": _utc_now_iso(),
                    "actor": f"human:{approver_name}",
                    "action": "human_decision_recorded",
                    "status": record.status,
                    "details": {
                        "approval_id": approval_id,
                        "decision": decision,
                        "notes": notes,
                    },
                }
            ]
            if decision == "reject":
                return {
                    "outcome": "PAYMENT_REJECTED_BY_APPROVER",
                    "approval_decision": record.model_dump(),
                    "audit_log": audit,
                }
            return {
                "approval_decision": record.model_dump(),
                "audit_log": audit,
            }

        def route_after_payment_gate(
            state: P2PState,
        ) -> Literal["payment_step", "__end__"]:
            decision = (state.get("approval_decision") or {}).get("status")
            if decision == "approved":
                return "payment_step"
            return "__end__"

        def payment_step_node(state: P2PState) -> dict[str, Any]:
            audit: list[dict[str, Any]] = []
            invoice_id = (
                state["invoice_data"]["invoice_id"]
                if state.get("invoice_data")
                else state["input_value"]
            )
            approval_id = str(state.get("approval_id") or "")
            resp = mcp_client.call_tool(
                PAYMENT_STEP_AGENT,
                "create_payment_instruction",
                {"invoice_id": invoice_id, "approval_id": approval_id},
                audit_log=audit,
            )
            if not resp.get("ok"):
                raise RuntimeError(resp.get("error", "Payment instruction creation refused."))
            return {
                "outcome": "PAYMENT_INSTRUCTION_CREATED",
                "payment_instruction": resp["payment_instruction"],
                "audit_log": audit,
            }

        builder = StateGraph(P2PState)
        builder.add_node("supervisor", supervisor_node)
        builder.add_node("vendor_selection", vendor_selection_node)
        builder.add_node("po_drafting", po_drafting_node)
        builder.add_node("po_approval_gate", po_approval_gate_node)
        builder.add_node("three_way_match", three_way_match_node)
        builder.add_node("payment_approval_gate", payment_approval_gate_node)
        builder.add_node("payment_step", payment_step_node)

        builder.add_edge(START, "supervisor")
        builder.add_conditional_edges(
            "supervisor",
            route_after_supervisor,
            {
                "vendor_selection": "vendor_selection",
                "po_drafting": "po_drafting",
                "three_way_match": "three_way_match",
                "__end__": END,
            },
        )
        builder.add_edge("vendor_selection", "po_drafting")
        builder.add_conditional_edges(
            "po_drafting",
            route_after_po_drafting,
            {"po_approval_gate": "po_approval_gate", "__end__": END},
        )
        builder.add_edge("po_approval_gate", END)

        builder.add_conditional_edges(
            "three_way_match",
            route_after_match,
            {"payment_approval_gate": "payment_approval_gate", "__end__": END},
        )
        builder.add_conditional_edges(
            "payment_approval_gate",
            route_after_payment_gate,
            {"payment_step": "payment_step", "__end__": END},
        )
        builder.add_edge("payment_step", END)

        return builder.compile(checkpointer=self._checkpointer)

    def _snapshot_to_response(self, run_id: str) -> dict[str, Any] | None:
        config = {"configurable": {"thread_id": run_id}}
        snapshot = self._graph.get_state(config)
        values = snapshot.values if snapshot else None
        if not values:
            return None

        approval_prompt: dict[str, Any] | None = None
        for task in getattr(snapshot, "tasks", ()) or ():
            interrupts = getattr(task, "interrupts", ()) or ()
            if interrupts:
                val = getattr(interrupts[0], "value", None)
                approval_prompt = val if isinstance(val, dict) else {"summary": str(val)}
                break

        status = "awaiting_approval" if approval_prompt is not None else "completed"
        return {
            "run_id": run_id,
            "trigger_type": values.get("trigger_type"),
            "input": values.get("input_value"),
            "status": status,
            "outcome": values.get("outcome"),
            "flags": list(values.get("flags") or []),
            "first_agent": values.get("first_agent", "none"),
            "vendor_id": values.get("vendor_id"),
            "subtotal_egp": values.get("subtotal_egp"),
            "approval_id": values.get("approval_id"),
            "approval_prompt": approval_prompt,
            "po_draft": values.get("po_draft"),
            "match_result": values.get("match_result"),
            "payment_instruction": values.get("payment_instruction"),
            "staff_response": values.get("staff_response"),
            "model_calls": int(values.get("model_calls", 0)),
            "audit_log": list(values.get("audit_log") or []),
        }

    def start_run(
        self,
        trigger_type: TriggerType,
        input_value: str,
        run_id: str | None = None,
        case_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a new P2P graph run and return its state (completed or paused at interrupt)."""
        resolved_run_id = run_id or f"run-{uuid.uuid4().hex[:10]}"
        tags = [t for t in (case_id, trigger_type) if t]
        config: dict[str, Any] = {
            "configurable": {"thread_id": resolved_run_id},
            "tags": tags,
            "metadata": {
                "run_id": resolved_run_id,
                "case_id": case_id,
                "trigger_type": trigger_type,
                "input": input_value,
            },
            "run_name": f"qamh-p2p:{case_id or trigger_type}",
        }
        initial_state: P2PState = {
            "run_id": resolved_run_id,
            "case_id": case_id,
            "trigger_type": trigger_type,
            "input_value": input_value,
            "flags": [],
            "model_calls": 0,
            "audit_log": [],
        }
        self._graph.invoke(initial_state, config=config)
        resp = self._snapshot_to_response(resolved_run_id)
        if resp is None:
            raise RuntimeError(f"Failed to read state after starting run '{resolved_run_id}'.")
        return resp

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Read current persisted state for run_id, or None if not found."""
        return self._snapshot_to_response(run_id)

    def resume_run(
        self,
        run_id: str,
        decision: DecisionType,
        approver_name: str,
        notes: str = "",
    ) -> dict[str, Any]:
        """Resume a paused interrupt with a human approve or reject decision."""
        if decision not in ("approve", "reject"):
            raise ValueError(f"Invalid decision '{decision}'. Expected 'approve' or 'reject'.")
        clean_name = (approver_name or "").strip()
        if not clean_name:
            raise ValueError("approver_name must be a non-empty string.")

        current = self.get_run(run_id)
        if current is None:
            raise KeyError(f"Run '{run_id}' not found.")
        if current["status"] != "awaiting_approval":
            raise ValueError(f"Run '{run_id}' is not awaiting approval (status={current['status']}).")

        config: dict[str, Any] = {
            "configurable": {"thread_id": run_id},
            "tags": ["human_decision", decision],
            "metadata": {"run_id": run_id, "approver_name": clean_name, "decision": decision},
            "run_name": f"qamh-p2p:resume:{decision}",
        }
        self._graph.invoke(
            Command(
                resume={
                    "decision": decision,
                    "approver_name": clean_name,
                    "notes": notes,
                }
            ),
            config=config,
        )
        updated = self._snapshot_to_response(run_id)
        if updated is None:
            raise RuntimeError(f"Failed to read state after resuming run '{run_id}'.")
        return updated

    def export_mermaid(self) -> str:
        """Return the exact Mermaid diagram generated from the compiled LangGraph graph."""
        return self._graph.get_graph().draw_mermaid().strip()
