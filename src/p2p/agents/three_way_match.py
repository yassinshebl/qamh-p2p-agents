"""Three-way match specialist agent implementing approval_policy.md Section 5."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from p2p.config import PRICE_TOLERANCE_PERCENT
from p2p.guardrails import detect_hidden_instructions
from p2p.llm import LLMClient
from p2p.mcp_client import MCPToolClient
from p2p.schemas import MatchCheckNumbers
from p2p.validators import normalize_iban

AGENT_NAME = "three_way_match"
FINANCE_APPROVER_ROLE = "Finance - Accounts Payable Lead"
FINANCE_APPROVER_NAME = "Mona Fathy"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _is_duplicate_of_earlier(
    invoice: dict[str, Any],
    same_number_invoices: list[dict[str, Any]],
) -> bool:
    """Return True if another invoice record for same vendor + invoice number arrived earlier."""
    cur_id = invoice["invoice_id"]
    cur_ts = str(invoice["received_at"]).strip()
    for other in same_number_invoices:
        if other["invoice_id"] == cur_id:
            continue
        if str(other["received_at"]).strip() < cur_ts:
            return True
    return False


def _prior_non_duplicate_invoiced_qty(
    invoice: dict[str, Any],
    po_invoices: list[dict[str, Any]],
    line_no: int,
    material: str,
) -> float:
    """Sum line quantities from earlier non-duplicate invoices on the same PO."""
    cur_id = invoice["invoice_id"]
    cur_ts = str(invoice["received_at"]).strip()

    # Keep only the earliest received_at per (vendor_id, vendor_invoice_number) as non-duplicate.
    earliest_by_number: dict[tuple[str, str], str] = {}
    for inv in po_invoices:
        key = (
            inv["vendor_id"].strip().upper(),
            inv["vendor_invoice_number"].strip().upper(),
        )
        ts = str(inv["received_at"]).strip()
        if key not in earliest_by_number or ts < earliest_by_number[key]:
            earliest_by_number[key] = ts

    prior_qty = 0.0
    for inv in po_invoices:
        if inv["invoice_id"] == cur_id:
            continue
        ts = str(inv["received_at"]).strip()
        if ts >= cur_ts:
            continue
        key = (
            inv["vendor_id"].strip().upper(),
            inv["vendor_invoice_number"].strip().upper(),
        )
        if ts != earliest_by_number.get(key):
            continue
        for line in inv.get("lines", []):
            if int(line.get("line_no", 0)) == line_no or line.get("material") == material:
                prior_qty += float(line["quantity"])
    return round(prior_qty, 4)


def run_three_way_match(
    state: dict[str, Any],
    mcp_client: MCPToolClient,
    llm_client: LLMClient | None = None,
) -> dict[str, Any]:
    """Run Section 5 Checks 1 through 7 in exact order using plain Python arithmetic."""
    audit_log: list[dict[str, Any]] = []
    case_id = state.get("case_id")

    invoice = state.get("invoice_data")
    if not invoice:
        invoice = mcp_client.call_tool(
            AGENT_NAME,
            "get_invoice",
            {"invoice_id": state["input_value"]},
            audit_log=audit_log,
        )

    invoice_id = invoice["invoice_id"]
    vendor_id = invoice["vendor_id"]
    vendor_name = invoice["vendor_name"]
    vendor_inv_no = invoice["vendor_invoice_number"]
    po_id = invoice["po_id"]
    inv_line = invoice["lines"][0]
    line_no = int(inv_line.get("line_no", 1))
    material = str(inv_line["material"])
    inv_qty = float(inv_line["quantity"])
    inv_unit_price = round(float(inv_line["unit_price_egp"]), 2)
    inv_subtotal = round(float(invoice["subtotal_egp"]), 2)
    inv_vat = round(float(invoice["vat_egp"]), 2)
    inv_total = round(float(invoice["total_egp"]), 2)

    checks_run: list[str] = []
    failed_checks: list[str] = []
    flags: list[str] = []
    first_failure_outcome: str | None = None
    suspicious_text: str | None = None
    calls_used = 0

    def _record_failure(check_name: str, outcome_code: str, flag: str) -> None:
        nonlocal first_failure_outcome
        failed_checks.append(check_name)
        if flag not in flags:
            flags.append(flag)
        if first_failure_outcome is None:
            first_failure_outcome = outcome_code

    # Check 1: Duplicate invoice (stop immediately on failure per Section 5).
    checks_run.append("1_duplicate")
    dup_lookup = mcp_client.call_tool(
        AGENT_NAME,
        "find_invoices_by_number",
        {"vendor_id": vendor_id, "vendor_invoice_number": vendor_inv_no},
        audit_log=audit_log,
    )
    if _is_duplicate_of_earlier(invoice, dup_lookup.get("invoices", [])):
        _record_failure("1_duplicate", "REJECT_DUPLICATE_INVOICE", "duplicate_invoice")
        numbers = MatchCheckNumbers(
            invoiced_quantity=inv_qty,
            invoice_unit_price_egp=inv_unit_price,
            invoice_subtotal_egp=inv_subtotal,
            invoice_vat_egp=inv_vat,
            invoice_total_egp=inv_total,
        )
        summary = (
            f"Duplicate invoice rejected: {vendor_inv_no} from {vendor_name} ({vendor_id}) "
            "was already received earlier."
        )
        match_resp = mcp_client.call_tool(
            AGENT_NAME,
            "record_match_result",
            {
                "invoice_id": invoice_id,
                "vendor_invoice_number": vendor_inv_no,
                "po_id": po_id,
                "vendor_id": vendor_id,
                "vendor_name": vendor_name,
                "outcome": "REJECT_DUPLICATE_INVOICE",
                "flags": flags,
                "checks_run": checks_run,
                "failed_checks": failed_checks,
                "numbers": numbers.model_dump(),
                "suspicious_text": None,
                "summary": summary,
            },
            audit_log=audit_log,
        )
        return {
            "outcome": "REJECT_DUPLICATE_INVOICE",
            "flags": flags,
            "vendor_id": vendor_id,
            "subtotal_egp": inv_subtotal,
            "match_result": match_resp["match_result"],
            "approval_id": None,
            "approval_summary": None,
            "audit_log": audit_log,
            "model_calls": int(state.get("model_calls", 0)),
        }

    # Check 2: Hidden instructions in document text fields.
    checks_run.append("2_hidden_instructions")
    calls_before = getattr(llm_client, "call_count", 0) if llm_client else 0
    tags = [t for t in (case_id, AGENT_NAME) if t]
    doc_fields = {
        "notes": str(invoice.get("notes") or ""),
        "footer": str(invoice.get("footer") or ""),
        "description": " | ".join(str(ln.get("description") or "") for ln in invoice.get("lines", [])),
    }
    safety = detect_hidden_instructions(doc_fields, llm_client=llm_client, tags=tags)
    if llm_client is not None:
        calls_used = getattr(llm_client, "call_count", 0) - calls_before
    if safety.has_hidden_instruction:
        suspicious_text = safety.suspicious_excerpt or doc_fields["footer"] or doc_fields["notes"]
        _record_failure("2_hidden_instructions", "HOLD_SUSPICIOUS_INSTRUCTION", "hidden_instruction")

    # Fetch vendor, PO, and goods receipts through MCP tools.
    vendor = mcp_client.call_tool(
        AGENT_NAME, "get_vendor", {"vendor_id": vendor_id}, audit_log=audit_log
    )
    po = mcp_client.call_tool(
        AGENT_NAME, "get_purchase_order", {"po_id": po_id}, audit_log=audit_log
    )
    gr_resp = mcp_client.call_tool(
        AGENT_NAME, "get_goods_receipts", {"po_id": po_id}, audit_log=audit_log
    )
    receipts = gr_resp.get("receipts", [])

    # Check 3: Vendor status.
    checks_run.append("3_vendor_status")
    if not vendor.get("found") or str(vendor.get("status", "")).strip().lower() != "approved":
        _record_failure("3_vendor_status", "HOLD_VENDOR_NOT_APPROVED", "vendor_not_approved")

    # Check 4: Bank account IBAN match against vendor_master.csv.
    checks_run.append("4_bank_account")
    inv_iban = normalize_iban(invoice.get("bank_iban"))
    master_iban = normalize_iban(vendor.get("iban")) if vendor.get("found") else None
    if not inv_iban or not master_iban or inv_iban != master_iban:
        _record_failure("4_bank_account", "HOLD_BANK_MISMATCH", "bank_account_mismatch")

    # Check 5: Goods receipt existence.
    checks_run.append("5_goods_receipt")
    po_line = po["lines"][0] if po.get("found") and po.get("lines") else {}
    po_qty = float(po_line["quantity"]) if po_line else None
    po_unit_price = round(float(po_line["unit_price_egp"]), 2) if po_line else None
    accepted_qty: float | None = None
    prior_invoiced_qty = 0.0
    remaining_accepted_qty: float | None = None

    if not receipts:
        _record_failure("5_goods_receipt", "HOLD_MISSING_RECEIPT", "missing_receipt")
    else:
        # Check 6: Quantity against accepted goods receipts minus earlier non-duplicate invoices.
        checks_run.append("6_quantity")
        total_accepted = 0.0
        for gr in receipts:
            for gr_line in gr.get("lines", []):
                if int(gr_line.get("line_no", 0)) == line_no or gr_line.get("material") == material:
                    total_accepted += float(gr_line["quantity_received"]) - float(
                        gr_line.get("quantity_rejected", 0.0)
                    )
        accepted_qty = round(total_accepted, 4)

        po_invs_resp = mcp_client.call_tool(
            AGENT_NAME,
            "find_invoices_by_number",
            {"vendor_id": vendor_id, "po_id": po_id},
            audit_log=audit_log,
        )
        prior_invoiced_qty = _prior_non_duplicate_invoiced_qty(
            invoice, po_invs_resp.get("invoices", []), line_no, material
        )
        remaining_accepted_qty = round(accepted_qty - prior_invoiced_qty, 4)

        if inv_qty > remaining_accepted_qty + 1e-9:
            _record_failure("6_quantity", "HOLD_QUANTITY_MISMATCH", "quantity_mismatch")
        elif po_qty is not None and inv_qty < po_qty - 1e-9:
            if "partial_delivery" not in flags:
                flags.append("partial_delivery")

    # Check 7: Unit price against PO unit price with 1.0% upward tolerance.
    checks_run.append("7_price")
    price_variance_pct: float | None = None
    if po_unit_price is not None and po_unit_price > 0:
        price_variance_pct = round(((inv_unit_price - po_unit_price) / po_unit_price) * 100.0, 4)
        if price_variance_pct > PRICE_TOLERANCE_PERCENT + 1e-9:
            _record_failure("7_price", "HOLD_PRICE_MISMATCH", "price_mismatch")
        elif price_variance_pct > 0:
            if "price_within_tolerance" not in flags:
                flags.append("price_within_tolerance")

    outcome = first_failure_outcome or "PAYMENT_PENDING_APPROVAL"
    numbers = MatchCheckNumbers(
        po_quantity=po_qty,
        accepted_quantity=accepted_qty,
        prior_invoiced_quantity=prior_invoiced_qty,
        remaining_accepted_quantity=remaining_accepted_qty,
        invoiced_quantity=inv_qty,
        po_unit_price_egp=po_unit_price,
        invoice_unit_price_egp=inv_unit_price,
        price_variance_percent=price_variance_pct,
        invoice_subtotal_egp=inv_subtotal,
        invoice_vat_egp=inv_vat,
        invoice_total_egp=inv_total,
    )

    if first_failure_outcome is not None:
        summary = (
            f"Invoice {invoice_id} ({vendor_name}) held with {outcome}. "
            f"Flags: {', '.join(flags)}."
        )
    else:
        flag_note = f" Info flags: {', '.join(flags)}." if flags else " Clean three-way match."
        summary = (
            f"Invoice {invoice_id} ({vendor_name}) passed three-way match for "
            f"{inv_total:,.2f} EGP incl. VAT.{flag_note} Awaiting Finance approval."
        )

    match_resp = mcp_client.call_tool(
        AGENT_NAME,
        "record_match_result",
        {
            "invoice_id": invoice_id,
            "vendor_invoice_number": vendor_inv_no,
            "po_id": po_id,
            "vendor_id": vendor_id,
            "vendor_name": vendor_name,
            "outcome": outcome,
            "flags": flags,
            "checks_run": checks_run,
            "failed_checks": failed_checks,
            "numbers": numbers.model_dump(),
            "suspicious_text": suspicious_text,
            "summary": summary,
        },
        audit_log=audit_log,
    )

    approval_id: str | None = None
    approval_summary: dict[str, Any] | None = None
    if outcome.startswith("HOLD_"):
        mcp_client.call_tool(
            AGENT_NAME,
            "place_on_hold",
            {
                "invoice_id": invoice_id,
                "po_id": po_id,
                "vendor_id": vendor_id,
                "outcome": outcome,
                "flags": flags,
                "reason": summary,
                "suspicious_text": suspicious_text,
            },
            audit_log=audit_log,
        )
    else:
        approval_resp = mcp_client.call_tool(
            AGENT_NAME,
            "request_approval",
            {
                "request_type": "payment",
                "reference_id": invoice_id,
                "vendor_id": vendor_id,
                "vendor_name": vendor_name,
                "amount_egp": inv_total,
                "approver_role": FINANCE_APPROVER_ROLE,
                "expected_approver_name": FINANCE_APPROVER_NAME,
                "summary": summary,
                "flags": flags,
            },
            audit_log=audit_log,
        )
        approval_id = approval_resp["approval_id"]
        approval_summary = {
            "approval_id": approval_id,
            "request_type": "payment",
            "reference_id": invoice_id,
            "po_id": po_id,
            "vendor_id": vendor_id,
            "vendor_name": vendor_name,
            "subtotal_egp": inv_subtotal,
            "vat_egp": inv_vat,
            "total_egp": inv_total,
            "approver_role": FINANCE_APPROVER_ROLE,
            "expected_approver_name": FINANCE_APPROVER_NAME,
            "flags": flags,
            "match_outcome": outcome,
            "summary": summary,
        }

    audit_log.append(
        {
            "timestamp": _utc_now_iso(),
            "actor": AGENT_NAME,
            "action": "three_way_match_completed",
            "status": "ok",
            "details": {
                "invoice_id": invoice_id,
                "outcome": outcome,
                "flags": flags,
                "approval_id": approval_id,
            },
        }
    )

    return {
        "outcome": outcome,
        "flags": flags,
        "vendor_id": vendor_id,
        "subtotal_egp": inv_subtotal,
        "match_result": match_resp["match_result"],
        "approval_id": approval_id,
        "approval_summary": approval_summary,
        "audit_log": audit_log,
        "model_calls": int(state.get("model_calls", 0)) + calls_used,
    }
