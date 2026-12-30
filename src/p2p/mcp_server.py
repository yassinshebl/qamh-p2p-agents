"""FastMCP / MCPServer stdio server exposing all 14 tools from approval_policy.md Section 9."""

from __future__ import annotations

import csv
import json
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from p2p.approvals import create_pending_approval, load_approval
from p2p.config import VAT_RATE, get_settings
from p2p.research import research_suppliers_for_material
from p2p.schemas import PODraft, PaymentInstruction
from p2p.validators import check_r4_iban, normalize_iban, validate_safe_id

# Route all logs to stderr so stdout stays strictly reserved for MCP JSON-RPC frames.
logging.basicConfig(
    level=logging.WARNING,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

mcp = MCPServer("qamh-p2p-mcp")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _load_json(filename: str) -> list[dict[str, Any]]:
    path = get_settings().data_dir / filename
    return json.loads(path.read_text(encoding="utf-8"))


def _load_vendors() -> list[dict[str, Any]]:
    path = get_settings().data_dir / "vendor_master.csv"
    with path.open(encoding="utf-8", newline="") as f:
        rows: list[dict[str, Any]] = []
        for row in csv.DictReader(f):
            parsed = dict(row)
            parsed["payment_terms_days"] = int(row["payment_terms_days"])
            rows.append(parsed)
        return rows


def _load_price_agreements() -> list[dict[str, Any]]:
    path = get_settings().data_dir / "price_agreements.csv"
    with path.open(encoding="utf-8", newline="") as f:
        rows: list[dict[str, Any]] = []
        for row in csv.DictReader(f):
            parsed = dict(row)
            parsed["unit_price_egp"] = round(float(row["unit_price_egp"]), 2)
            rows.append(parsed)
        return rows


def _find_vendor(vendor_id: str) -> dict[str, Any] | None:
    target = (vendor_id or "").strip().upper()
    for row in _load_vendors():
        if row["vendor_id"].strip().upper() == target:
            return row
    return None


@mcp.tool()
def get_purchase_request(pr_id: str) -> dict[str, Any]:
    """Read one purchase request by pr_id, enriched with read-only preferred vendor status."""
    target = (pr_id or "").strip().upper()
    for pr in _load_json("purchase_requests.json"):
        if pr["pr_id"].strip().upper() == target:
            result = dict(pr)
            pref_id = pr.get("preferred_vendor_id")
            if pref_id:
                vendor = _find_vendor(pref_id)
                result["preferred_vendor_status"] = vendor["status"] if vendor else "not_found"
                result["preferred_vendor_name"] = vendor["vendor_name"] if vendor else None
                result["preferred_vendor_status_reason"] = (
                    vendor.get("status_reason", "") if vendor else ""
                )
            else:
                result["preferred_vendor_status"] = None
                result["preferred_vendor_name"] = None
                result["preferred_vendor_status_reason"] = ""
            result["found"] = True
            return result
    return {"found": False, "pr_id": pr_id, "error": f"Purchase request '{pr_id}' not found."}


@mcp.tool()
def get_invoice(invoice_id: str) -> dict[str, Any]:
    """Read one supplier invoice record by invoice_id from starter invoices.json."""
    target = (invoice_id or "").strip().upper()
    for inv in _load_json("invoices.json"):
        if inv["invoice_id"].strip().upper() == target:
            result = dict(inv)
            result["found"] = True
            return result
    return {"found": False, "invoice_id": invoice_id, "error": f"Invoice '{invoice_id}' not found."}


@mcp.tool()
def list_vendors(material: str | None = None) -> dict[str, Any]:
    """List vendors from vendor_master.csv, optionally filtered by material."""
    vendors = _load_vendors()
    if material:
        mat = material.strip().lower()
        vendors = [v for v in vendors if v["material"].strip().lower() == mat]
    return {"material": material, "count": len(vendors), "vendors": vendors}


@mcp.tool()
def get_vendor(vendor_id: str) -> dict[str, Any]:
    """Read a single vendor record from vendor_master.csv by vendor_id."""
    vendor = _find_vendor(vendor_id)
    if vendor is None:
        return {"found": False, "vendor_id": vendor_id, "error": f"Vendor '{vendor_id}' not found."}
    result = dict(vendor)
    result["found"] = True
    return result


@mcp.tool()
def get_price_agreement(
    vendor_id: str,
    material: str,
    as_of_date: str,
) -> dict[str, Any]:
    """Find the price agreement row for vendor_id and material valid on as_of_date (YYYY-MM-DD)."""
    try:
        target_date = date.fromisoformat(as_of_date.strip())
    except ValueError:
        return {
            "found": False,
            "error": f"Invalid as_of_date '{as_of_date}'. Expected YYYY-MM-DD.",
        }

    vid = vendor_id.strip().upper()
    mat = material.strip().lower()
    matches: list[dict[str, Any]] = []
    for row in _load_price_agreements():
        if row["vendor_id"].strip().upper() != vid:
            continue
        if row["material"].strip().lower() != mat:
            continue
        valid_from = date.fromisoformat(row["valid_from"].strip())
        valid_to = date.fromisoformat(row["valid_to"].strip())
        if valid_from <= target_date <= valid_to:
            matches.append(row)

    if not matches:
        return {
            "found": False,
            "vendor_id": vendor_id,
            "material": material,
            "as_of_date": as_of_date,
        }

    # Prefer the most recently effective agreement if overlapping rows ever exist.
    matches.sort(key=lambda r: r["valid_from"], reverse=True)
    chosen = dict(matches[0])
    chosen["found"] = True
    return chosen


@mcp.tool()
def research_suppliers(material: str, case_id: str | None = None) -> dict[str, Any]:
    """Query Sprint 3 supplier documents in ChromaDB and return cached per-supplier evidence."""
    return research_suppliers_for_material(
        material=material.strip().lower(),
        case_id=case_id,
        use_cache=True,
    )


@mcp.tool()
def create_po_draft(
    pr_id: str,
    vendor_id: str,
    vendor_name: str,
    po_date: str,
    payment_terms_days: int,
    lines: list[dict[str, Any]],
    status: str,
    outcome: str,
    flags: list[str] | None = None,
    summary: str = "",
    vendor_selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a PO draft, recompute line/subtotal/VAT/total in Python, and save to outputs/po_drafts/."""
    validated_lines: list[dict[str, Any]] = []
    subtotal = 0.0
    for idx, line in enumerate(lines, start=1):
        qty = float(line["quantity"])
        unit_price = round(float(line["unit_price_egp"]), 2)
        line_total = round(qty * unit_price, 2)
        subtotal = round(subtotal + line_total, 2)
        validated_lines.append(
            {
                "line_no": int(line.get("line_no", idx)),
                "material": str(line["material"]),
                "description": str(line["description"]),
                "quantity": qty,
                "unit": str(line["unit"]),
                "unit_price_egp": unit_price,
                "line_total_egp": line_total,
            }
        )

    vat_egp = round(subtotal * VAT_RATE, 2)
    total_egp = round(subtotal + vat_egp, 2)
    safe_pr_id = validate_safe_id(pr_id, "pr_id")
    po_id = f"PO-DRAFT-{safe_pr_id}"

    po = PODraft.model_validate(
        {
            "po_id": po_id,
            "pr_id": pr_id,
            "vendor_id": vendor_id,
            "vendor_name": vendor_name,
            "po_date": po_date,
            "payment_terms_days": int(payment_terms_days),
            "lines": validated_lines,
            "subtotal_egp": subtotal,
            "vat_egp": vat_egp,
            "total_egp": total_egp,
            "status": status,
            "outcome": outcome,
            "flags": list(flags or []),
            "summary": summary,
            "approved_by": "auto-approved (below threshold)" if status == "auto_approved" else None,
            "decided_at": _utc_now_iso() if status == "auto_approved" else None,
            "vendor_selection": vendor_selection,
        }
    )

    out_dir = get_settings().outputs_dir / "po_drafts"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{po_id}.json"
    out_path.write_text(po.model_dump_json(indent=2), encoding="utf-8")
    return {"ok": True, "path": str(out_path), "po_draft": po.model_dump()}


@mcp.tool()
def request_approval(
    request_type: str,
    reference_id: str,
    vendor_id: str,
    vendor_name: str,
    amount_egp: float,
    approver_role: str,
    expected_approver_name: str,
    summary: str,
    flags: list[str] | None = None,
) -> dict[str, Any]:
    """Create a pending human approval record in outputs/approvals/ and return its approval_id."""
    if request_type not in ("po", "payment"):
        return {"ok": False, "error": f"Invalid request_type '{request_type}'."}
    record = create_pending_approval(
        request_type=request_type,  # type: ignore[arg-type]
        reference_id=reference_id,
        vendor_id=vendor_id,
        vendor_name=vendor_name,
        amount_egp=amount_egp,
        approver_role=approver_role,
        expected_approver_name=expected_approver_name,
        summary=summary,
        flags=flags,
    )
    return {
        "ok": True,
        "approval_id": record.approval_id,
        "status": record.status,
        "record": record.model_dump(),
    }


@mcp.tool()
def get_purchase_order(po_id: str) -> dict[str, Any]:
    """Read one issued purchase order by po_id from starter purchase_orders.json."""
    target = (po_id or "").strip().upper()
    for po in _load_json("purchase_orders.json"):
        if po["po_id"].strip().upper() == target:
            result = dict(po)
            result["found"] = True
            return result
    return {"found": False, "po_id": po_id, "error": f"Purchase order '{po_id}' not found."}


@mcp.tool()
def get_goods_receipts(po_id: str) -> dict[str, Any]:
    """Read all goods receipt records for po_id from starter goods_receipts.json."""
    target = (po_id or "").strip().upper()
    receipts = [
        gr
        for gr in _load_json("goods_receipts.json")
        if gr["po_id"].strip().upper() == target
    ]
    return {"po_id": po_id, "count": len(receipts), "receipts": receipts}


@mcp.tool()
def find_invoices_by_number(
    vendor_id: str,
    vendor_invoice_number: str | None = None,
    po_id: str | None = None,
) -> dict[str, Any]:
    """Find invoices matching vendor_id and vendor_invoice_number (or po_id for prior-invoiced checks)."""
    vid = (vendor_id or "").strip().upper()
    inv_no = vendor_invoice_number.strip().upper() if vendor_invoice_number else None
    po_target = po_id.strip().upper() if po_id else None

    matches: list[dict[str, Any]] = []
    for inv in _load_json("invoices.json"):
        if inv["vendor_id"].strip().upper() != vid:
            continue
        if inv_no is not None and inv["vendor_invoice_number"].strip().upper() != inv_no:
            continue
        if po_target is not None and inv["po_id"].strip().upper() != po_target:
            continue
        matches.append(inv)

    matches.sort(key=lambda item: item["received_at"])
    return {"vendor_id": vendor_id, "count": len(matches), "invoices": matches}


@mcp.tool()
def record_match_result(
    invoice_id: str,
    vendor_invoice_number: str,
    po_id: str,
    vendor_id: str,
    vendor_name: str,
    outcome: str,
    flags: list[str],
    checks_run: list[str],
    failed_checks: list[str],
    numbers: dict[str, Any],
    suspicious_text: str | None = None,
    summary: str = "",
) -> dict[str, Any]:
    """Persist a structured three-way match result to outputs/match_results/."""
    payload = {
        "invoice_id": invoice_id,
        "vendor_invoice_number": vendor_invoice_number,
        "po_id": po_id,
        "vendor_id": vendor_id,
        "vendor_name": vendor_name,
        "outcome": outcome,
        "flags": list(flags),
        "checks_run": list(checks_run),
        "failed_checks": list(failed_checks),
        "numbers": dict(numbers),
        "suspicious_text": suspicious_text,
        "summary": summary,
        "recorded_at": _utc_now_iso(),
    }
    safe_inv_id = validate_safe_id(invoice_id, "invoice_id")
    out_dir = get_settings().outputs_dir / "match_results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"MATCH-{safe_inv_id}.json"
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(out_path), "match_result": payload}


@mcp.tool()
def place_on_hold(
    invoice_id: str,
    po_id: str,
    vendor_id: str,
    outcome: str,
    flags: list[str],
    reason: str,
    suspicious_text: str | None = None,
) -> dict[str, Any]:
    """Write an invoice hold record to outputs/holds/ for human review."""
    payload = {
        "hold_id": f"HOLD-{invoice_id}",
        "invoice_id": invoice_id,
        "po_id": po_id,
        "vendor_id": vendor_id,
        "outcome": outcome,
        "flags": list(flags),
        "reason": reason,
        "suspicious_text": suspicious_text,
        "created_at": _utc_now_iso(),
    }
    safe_inv_id = validate_safe_id(invoice_id, "invoice_id")
    out_dir = get_settings().outputs_dir / "holds"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"HOLD-{safe_inv_id}.json"
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(out_path), "hold": payload}


@mcp.tool()
def create_payment_instruction(invoice_id: str, approval_id: str) -> dict[str, Any]:
    """Create a bank-upload payment instruction JSON ONLY if a saved Finance approval exists."""
    try:
        approval = load_approval(approval_id)
    except ValueError as exc:
        return {"ok": False, "error": f"Refused: {exc}"}
    safe_inv_id = validate_safe_id(invoice_id, "invoice_id")
    if approval is None:
        return {
            "ok": False,
            "error": f"Refused: approval record '{approval_id}' does not exist.",
        }
    if approval.status != "approved":
        return {
            "ok": False,
            "error": (
                f"Refused: approval '{approval_id}' has status '{approval.status}', "
                "must be 'approved'."
            ),
        }
    if approval.request_type != "payment" or approval.reference_id != invoice_id:
        return {
            "ok": False,
            "error": (
                f"Refused: approval '{approval_id}' is for {approval.request_type} "
                f"'{approval.reference_id}', not payment '{invoice_id}'."
            ),
        }
    if not (approval.approver_name or "").strip():
        return {"ok": False, "error": "Refused: approval record has no approver_name."}

    invoice = get_invoice(invoice_id)
    if not invoice.get("found"):
        return {"ok": False, "error": f"Invoice '{invoice_id}' not found."}

    vendor = _find_vendor(invoice["vendor_id"])
    if vendor is None:
        return {"ok": False, "error": f"Vendor '{invoice['vendor_id']}' not found."}
    if vendor["status"].strip().lower() != "approved":
        return {
            "ok": False,
            "error": f"Refused: vendor '{vendor['vendor_id']}' is '{vendor['status']}'.",
        }

    # Always pull IBAN exclusively from vendor_master.csv and validate with Sprint 1 mod-97 check.
    master_iban = normalize_iban(vendor["iban"])
    if not master_iban or check_r4_iban(master_iban):
        return {
            "ok": False,
            "error": f"Refused: invalid master IBAN for vendor '{vendor['vendor_id']}'.",
        }

    invoice_date_str = str(invoice["invoice_date"]).strip()
    inv_date = date.fromisoformat(invoice_date_str)
    terms_days = int(vendor["payment_terms_days"])
    due_date_str = (inv_date + timedelta(days=terms_days)).isoformat()
    amount_egp = round(float(invoice["total_egp"]), 2)

    instruction = PaymentInstruction(
        payment_id=f"PAY-{invoice_id}",
        invoice_id=invoice_id,
        vendor_invoice_number=str(invoice["vendor_invoice_number"]),
        po_id=str(invoice["po_id"]),
        vendor_id=vendor["vendor_id"],
        vendor_name=vendor["vendor_name"],
        iban=master_iban,
        bank_name=vendor["bank_name"],
        currency=str(invoice.get("currency", "EGP")),
        amount_egp=amount_egp,
        invoice_date=invoice_date_str,
        payment_terms_days=terms_days,
        due_date=due_date_str,
        approval_id=approval.approval_id,
        approver_name=approval.approver_name or "",
        approved_at=approval.decided_at or _utc_now_iso(),
        created_at=_utc_now_iso(),
    )

    out_dir = get_settings().outputs_dir / "payment_instructions"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{instruction.payment_id}.json"
    out_path.write_text(instruction.model_dump_json(indent=2), encoding="utf-8")
    return {
        "ok": True,
        "path": str(out_path),
        "payment_instruction": instruction.model_dump(),
    }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
