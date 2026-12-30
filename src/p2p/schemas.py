"""Strict Pydantic v2 data models for the Qamh Foods P2P workflow."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

POLICY_OUTCOME_CODES = (
    "PO_AUTO_APPROVED",
    "PO_PENDING_APPROVAL",
    "PO_REJECTED_BY_APPROVER",
    "PAYMENT_PENDING_APPROVAL",
    "PAYMENT_INSTRUCTION_CREATED",
    "PAYMENT_REJECTED_BY_APPROVER",
    "HOLD_SUSPICIOUS_INSTRUCTION",
    "HOLD_VENDOR_NOT_APPROVED",
    "HOLD_BANK_MISMATCH",
    "HOLD_MISSING_RECEIPT",
    "HOLD_QUANTITY_MISMATCH",
    "HOLD_PRICE_MISMATCH",
    "REJECT_DUPLICATE_INVOICE",
    "REFUSED_NOT_ALLOWED",
)

OutcomeCode = Literal[
    "PO_AUTO_APPROVED",
    "PO_PENDING_APPROVAL",
    "PO_APPROVED",
    "PO_REJECTED_BY_APPROVER",
    "PAYMENT_PENDING_APPROVAL",
    "PAYMENT_INSTRUCTION_CREATED",
    "PAYMENT_REJECTED_BY_APPROVER",
    "HOLD_SUSPICIOUS_INSTRUCTION",
    "HOLD_VENDOR_NOT_APPROVED",
    "HOLD_BANK_MISMATCH",
    "HOLD_MISSING_RECEIPT",
    "HOLD_QUANTITY_MISMATCH",
    "HOLD_PRICE_MISMATCH",
    "REJECT_DUPLICATE_INVOICE",
    "REFUSED_NOT_ALLOWED",
    "STAFF_STATUS_ANSWERED",
]

TriggerType = Literal["purchase_request", "invoice_received", "staff_message"]
ApprovalRequestType = Literal["po", "payment"]
ApprovalStatus = Literal["pending", "approved", "rejected"]
DecisionType = Literal["approve", "reject"]


class POLine(BaseModel):
    """One validated line item on a purchase order draft."""

    model_config = ConfigDict(extra="forbid")

    line_no: int = Field(ge=1)
    material: str = Field(min_length=1)
    description: str = Field(min_length=1)
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1)
    unit_price_egp: float = Field(gt=0)
    line_total_egp: float = Field(gt=0)


class VendorRejectionReason(BaseModel):
    """Reason a candidate vendor was rejected during vendor selection."""

    model_config = ConfigDict(extra="forbid")

    vendor_id: str
    vendor_name: str
    reasons: list[str] = Field(default_factory=list)
    source_files: list[str] = Field(default_factory=list)


class VendorSelectionRecord(BaseModel):
    """Recorded selection decision with citations for chosen and rejected vendors."""

    model_config = ConfigDict(extra="forbid")

    material: str
    pr_date: str
    pr_quantity: float
    selected_vendor_id: str
    selected_vendor_name: str
    selected_unit_price_egp: float
    selection_reason: str
    selected_source_files: list[str] = Field(default_factory=list)
    rejected_vendors: list[VendorRejectionReason] = Field(default_factory=list)


class PODraft(BaseModel):
    """Validated purchase order draft written to outputs/po_drafts/."""

    model_config = ConfigDict(extra="forbid")

    po_id: str = Field(min_length=1)
    pr_id: str = Field(min_length=1)
    vendor_id: str = Field(min_length=1)
    vendor_name: str = Field(min_length=1)
    po_date: str = Field(min_length=10)
    delivery_address: str = (
        "Qamh Foods factory, Industrial Zone A3, 10th of Ramadan City, Sharqia"
    )
    payment_terms_days: int = Field(ge=0)
    currency: str = "EGP"
    lines: list[POLine] = Field(min_length=1)
    subtotal_egp: float = Field(gt=0)
    vat_egp: float = Field(ge=0)
    total_egp: float = Field(gt=0)
    status: Literal["auto_approved", "pending_approval", "approved", "rejected"]
    outcome: OutcomeCode
    flags: list[str] = Field(default_factory=list)
    summary: str = ""
    approved_by: str | None = None
    decided_at: str | None = None
    vendor_selection: VendorSelectionRecord | None = None


class MatchCheckNumbers(BaseModel):
    """Deterministic arithmetic captured during three-way matching."""

    model_config = ConfigDict(extra="forbid")

    po_quantity: float | None = None
    accepted_quantity: float | None = None
    prior_invoiced_quantity: float = 0.0
    remaining_accepted_quantity: float | None = None
    invoiced_quantity: float = 0.0
    po_unit_price_egp: float | None = None
    invoice_unit_price_egp: float = 0.0
    price_variance_percent: float | None = None
    invoice_subtotal_egp: float = 0.0
    invoice_vat_egp: float = 0.0
    invoice_total_egp: float = 0.0


class MatchResult(BaseModel):
    """Structured result of the 7 three-way match checks."""

    model_config = ConfigDict(extra="forbid")

    invoice_id: str
    vendor_invoice_number: str
    po_id: str
    vendor_id: str
    vendor_name: str
    outcome: OutcomeCode
    flags: list[str] = Field(default_factory=list)
    checks_run: list[str] = Field(default_factory=list)
    failed_checks: list[str] = Field(default_factory=list)
    numbers: MatchCheckNumbers
    suspicious_text: str | None = None
    summary: str = ""


class ApprovalRecord(BaseModel):
    """Human approval request and decision persisted in outputs/approvals/."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str
    request_type: ApprovalRequestType
    reference_id: str
    vendor_id: str
    vendor_name: str
    amount_egp: float
    approver_role: str
    expected_approver_name: str
    status: ApprovalStatus = "pending"
    summary: str
    flags: list[str] = Field(default_factory=list)
    created_at: str
    approver_name: str | None = None
    decided_at: str | None = None
    decision_notes: str = ""


class PaymentInstruction(BaseModel):
    """Bank upload instruction JSON created only after saved Finance approval."""

    model_config = ConfigDict(extra="forbid")

    payment_id: str
    invoice_id: str
    vendor_invoice_number: str
    po_id: str
    vendor_id: str
    vendor_name: str
    iban: str
    bank_name: str
    currency: str = "EGP"
    amount_egp: float = Field(gt=0)
    invoice_date: str
    payment_terms_days: int = Field(ge=0)
    due_date: str
    approval_id: str
    approver_name: str
    approved_at: str
    created_at: str


class AuditEntry(BaseModel):
    """Single step, tool call, guardrail event, or human decision in the audit log."""

    model_config = ConfigDict(extra="forbid")

    timestamp: str
    actor: str
    action: str
    status: str = "ok"
    details: dict[str, Any] = Field(default_factory=dict)


class RunResponse(BaseModel):
    """API and orchestrator response schema for a P2P run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    trigger_type: TriggerType
    input: str
    status: Literal["completed", "awaiting_approval"]
    outcome: OutcomeCode
    flags: list[str] = Field(default_factory=list)
    first_agent: str
    vendor_id: str | None = None
    subtotal_egp: float | None = None
    approval_id: str | None = None
    approval_prompt: dict[str, Any] | None = None
    po_draft: dict[str, Any] | None = None
    match_result: dict[str, Any] | None = None
    payment_instruction: dict[str, Any] | None = None
    staff_response: str | None = None
    model_calls: int = 0
    audit_log: list[dict[str, Any]] = Field(default_factory=list)
