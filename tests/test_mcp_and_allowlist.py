"""Tests for Task 4: 14-tool FastMCP stdio server, allow-list client, and approvals store."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from p2p.approvals import load_approval, record_human_decision
from p2p.guardrails import ToolNotAllowedError
from p2p.mcp_client import MCPToolClient

EXPECTED_14_TOOLS = {
    "get_purchase_request",
    "get_invoice",
    "list_vendors",
    "get_vendor",
    "get_price_agreement",
    "research_suppliers",
    "create_po_draft",
    "request_approval",
    "get_purchase_order",
    "get_goods_receipts",
    "find_invoices_by_number",
    "record_match_result",
    "place_on_hold",
    "create_payment_instruction",
}


def test_mcp_stdio_lists_exact_14_tools_and_enforces_allowlist(tmp_path: Path) -> None:
    outputs_dir = tmp_path / "outputs"
    cache_dir = tmp_path / "cache"
    env_overrides = {
        "P2P_OUTPUTS_DIR": str(outputs_dir),
        "P2P_CACHE_DIR": str(cache_dir),
    }

    with MCPToolClient(env_overrides=env_overrides) as client:
        tools = set(client.list_tools())
        assert tools == EXPECTED_14_TOOLS

        audit_log: list[dict] = []
        pr = client.call_tool(
            "supervisor",
            "get_purchase_request",
            {"pr_id": "PR-2611-05"},
            audit_log=audit_log,
        )
        assert pr["pr_id"] == "PR-2611-05"
        assert pr["preferred_vendor_id"] == "V-1006"
        assert pr["preferred_vendor_status"] == "blocked"

        # Supervisor is NOT allowed to call get_vendor.
        with pytest.raises(ToolNotAllowedError):
            client.call_tool(
                "supervisor",
                "get_vendor",
                {"vendor_id": "V-1006"},
                audit_log=audit_log,
            )
        assert any(e["action"] == "tool_call_refused" for e in audit_log)


def test_mcp_price_agreement_respects_valid_date_and_payment_requires_approval(tmp_path: Path) -> None:
    outputs_dir = tmp_path / "outputs"
    cache_dir = tmp_path / "cache"
    env_overrides = {
        "P2P_OUTPUTS_DIR": str(outputs_dir),
        "P2P_CACHE_DIR": str(cache_dir),
    }

    with MCPToolClient(env_overrides=env_overrides) as client:
        oct_price = client.call_tool(
            "po_drafting",
            "get_price_agreement",
            {"vendor_id": "V-1011", "material": "carton", "as_of_date": "2026-10-26"},
        )
        nov_price = client.call_tool(
            "po_drafting",
            "get_price_agreement",
            {"vendor_id": "V-1011", "material": "carton", "as_of_date": "2026-11-19"},
        )
        assert oct_price["found"] is True
        assert oct_price["unit_price_egp"] == 12.20
        assert nov_price["found"] is True
        assert nov_price["unit_price_egp"] == 12.50

        # Request pending approval via MCP tool.
        pending = client.call_tool(
            "three_way_match",
            "request_approval",
            {
                "request_type": "payment",
                "reference_id": "INVREC-0001",
                "vendor_id": "V-1001",
                "vendor_name": "Golden Spike Mills",
                "amount_egp": 1491120.0,
                "approver_role": "Finance - Accounts Payable Lead",
                "expected_approver_name": "Mona Fathy",
                "summary": "Clean match for INVREC-0001",
                "flags": [],
            },
        )
        approval_id = pending["approval_id"]

        # Payment instruction MUST refuse when approval is still pending or missing.
        refused_missing = client.call_tool(
            "payment_step",
            "create_payment_instruction",
            {"invoice_id": "INVREC-0001", "approval_id": "APR-DOES-NOT-EXIST"},
        )
        assert refused_missing["ok"] is False

        refused_pending = client.call_tool(
            "payment_step",
            "create_payment_instruction",
            {"invoice_id": "INVREC-0001", "approval_id": approval_id},
        )
        assert refused_pending["ok"] is False
        assert not (outputs_dir / "payment_instructions" / "PAY-INVREC-0001.json").exists()

        # Blank approver name must fail.
        with pytest.raises(ValueError, match="approver_name"):
            record_human_decision(approval_id, "approve", "   ", outputs_dir=outputs_dir)

        # Record real human approval, then create payment instruction.
        approved_rec = record_human_decision(
            approval_id, "approve", "Mona Fathy", notes="Verified", outputs_dir=outputs_dir
        )
        assert approved_rec.status == "approved"
        assert load_approval(approval_id, outputs_dir=outputs_dir).approver_name == "Mona Fathy"

        payment = client.call_tool(
            "payment_step",
            "create_payment_instruction",
            {"invoice_id": "INVREC-0001", "approval_id": approval_id},
        )
        assert payment["ok"] is True
        pi = payment["payment_instruction"]
        assert pi["iban"] == "EG530907648479845178792200596"
        # Invoice date 2026-11-05 + 45 days = 2026-12-20
        assert pi["due_date"] == "2026-12-20"
        assert pi["amount_egp"] == 1491120.0
        assert pi["approver_name"] == "Mona Fathy"

        saved_path = outputs_dir / "payment_instructions" / "PAY-INVREC-0001.json"
        assert saved_path.is_file()
        saved_json = json.loads(saved_path.read_text(encoding="utf-8"))
        assert saved_json["approval_id"] == approval_id


def test_path_traversal_ids_rejected(tmp_path: Path) -> None:
    """Important #3: IDs containing slashes or parent traversal must be rejected."""
    from p2p.approvals import create_pending_approval, load_approval
    from p2p.research import research_suppliers_for_material

    with pytest.raises(ValueError, match="Unsafe"):
        load_approval("../outside", outputs_dir=tmp_path)

    with pytest.raises(ValueError, match="Unsafe"):
        create_pending_approval(
            request_type="payment",
            reference_id="../evil",
            vendor_id="V-1001",
            vendor_name="Test",
            amount_egp=100.0,
            approver_role="Finance",
            expected_approver_name="Mona Fathy",
            summary="test",
            outputs_dir=tmp_path,
        )

    with pytest.raises(ValueError, match="Unsafe"):
        research_suppliers_for_material("../etc", cache_dir=tmp_path)
