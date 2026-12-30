"""Human approval persistence and decision recording outside the agent tool surface."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from p2p.config import get_settings
from p2p.schemas import ApprovalRecord, ApprovalRequestType, DecisionType, OutcomeCode
from p2p.validators import validate_safe_id


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _approvals_dir(outputs_dir: Path | None = None) -> Path:
    base = Path(outputs_dir) if outputs_dir is not None else get_settings().outputs_dir
    target = base / "approvals"
    target.mkdir(parents=True, exist_ok=True)
    return target


def make_approval_id(request_type: ApprovalRequestType, reference_id: str) -> str:
    """Build a deterministic, collision-free approval ID for a PO or payment."""
    safe_ref = validate_safe_id(reference_id, "reference_id")
    prefix = "PO" if request_type == "po" else "PAY"
    return f"APR-{prefix}-{safe_ref}"


def create_pending_approval(
    *,
    request_type: ApprovalRequestType,
    reference_id: str,
    vendor_id: str,
    vendor_name: str,
    amount_egp: float,
    approver_role: str,
    expected_approver_name: str,
    summary: str,
    flags: list[str] | None = None,
    outputs_dir: Path | None = None,
) -> ApprovalRecord:
    """Create and persist a pending approval record in outputs/approvals/."""
    approval_id = make_approval_id(request_type, reference_id)
    record = ApprovalRecord(
        approval_id=approval_id,
        request_type=request_type,
        reference_id=reference_id,
        vendor_id=vendor_id,
        vendor_name=vendor_name,
        amount_egp=round(float(amount_egp), 2),
        approver_role=approver_role,
        expected_approver_name=expected_approver_name,
        status="pending",
        summary=summary,
        flags=list(flags or []),
        created_at=_utc_now_iso(),
    )
    path = _approvals_dir(outputs_dir) / f"{approval_id}.json"
    path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    return record


def load_approval(
    approval_id: str,
    outputs_dir: Path | None = None,
) -> ApprovalRecord | None:
    """Load a saved approval record by ID, or return None if missing."""
    if not approval_id or not approval_id.strip():
        return None
    safe_id = validate_safe_id(approval_id, "approval_id")
    path = _approvals_dir(outputs_dir) / f"{safe_id}.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return ApprovalRecord.model_validate(data)


def record_human_decision(
    approval_id: str,
    decision: DecisionType,
    approver_name: str,
    notes: str = "",
    outputs_dir: Path | None = None,
) -> ApprovalRecord:
    """Persist a human approve/reject decision with non-empty approver identity."""
    clean_name = (approver_name or "").strip()
    if not clean_name:
        raise ValueError("approver_name must be a non-empty string.")
    if decision not in ("approve", "reject"):
        raise ValueError(f"Unsupported decision '{decision}'. Expected 'approve' or 'reject'.")

    existing = load_approval(approval_id, outputs_dir=outputs_dir)
    if existing is None:
        raise FileNotFoundError(f"Approval record '{approval_id}' not found.")

    updated = existing.model_copy(
        update={
            "status": "approved" if decision == "approve" else "rejected",
            "approver_name": clean_name,
            "decided_at": _utc_now_iso(),
            "decision_notes": (notes or "").strip(),
        }
    )
    path = _approvals_dir(outputs_dir) / f"{approval_id}.json"
    path.write_text(updated.model_dump_json(indent=2), encoding="utf-8")
    return updated


def update_po_draft_status(
    pr_id: str,
    status: str,
    outcome: OutcomeCode,
    approver_name: str,
    decided_at: str,
    outputs_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Update a saved PO draft JSON after a human approval or rejection decision."""
    base = Path(outputs_dir) if outputs_dir is not None else get_settings().outputs_dir
    safe_pr_id = validate_safe_id(pr_id, "pr_id")
    po_path = base / "po_drafts" / f"PO-DRAFT-{safe_pr_id}.json"
    if not po_path.is_file():
        return None
    data = json.loads(po_path.read_text(encoding="utf-8"))
    data["status"] = status
    data["outcome"] = outcome
    data["approved_by"] = approver_name
    data["decided_at"] = decided_at
    po_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data
