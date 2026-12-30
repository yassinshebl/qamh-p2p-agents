"""Tests for Task 7: FastAPI 3 endpoints with X-Demo-Token auth and HITL resume."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from p2p.api import create_app
from p2p.mcp_client import MCPToolClient
from p2p.supervisor import P2POrchestrator
from tests.test_procurement_logic import _seed_research_cache


@pytest.fixture(scope="module")
def api_client(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("api_suite")
    outputs_dir = root / "outputs"
    cache_dir = root / "cache"
    db_path = root / "checkpoints.db"
    _seed_research_cache(cache_dir)

    env_overrides = {
        "P2P_OUTPUTS_DIR": str(outputs_dir),
        "P2P_CACHE_DIR": str(cache_dir),
        "P2P_CHECKPOINT_DB": str(db_path),
    }
    with MCPToolClient(env_overrides=env_overrides) as mcp_client:
        orch = P2POrchestrator(
            mcp_client=mcp_client,
            llm_client=None,
            outputs_dir=outputs_dir,
            checkpoint_db_path=db_path,
        )
        app = create_app(orchestrator=orch, demo_token="secret-demo-token")
        with TestClient(app) as client:
            yield client, outputs_dir
        orch.close()


def test_health_and_demo_token_auth(api_client) -> None:
    client, _ = api_client
    assert client.get("/health").status_code == 200

    # Missing or wrong token must return 401.
    assert client.post("/runs", json={"trigger_type": "invoice_received", "input": "INVREC-0001"}).status_code == 401
    assert (
        client.post(
            "/runs",
            headers={"X-Demo-Token": "wrong"},
            json={"trigger_type": "invoice_received", "input": "INVREC-0001"},
        ).status_code
        == 401
    )


def test_demo_day_end_to_end_flows_via_api(api_client) -> None:
    client, outputs_dir = api_client
    headers = {"X-Demo-Token": "secret-demo-token"}

    # 1. PR-2611-01 -> PO_PENDING_APPROVAL
    r_pr = client.post(
        "/runs",
        headers=headers,
        json={"trigger_type": "purchase_request", "input": "PR-2611-01", "case_id": "EC-01"},
    )
    assert r_pr.status_code == 200
    pr_body = r_pr.json()
    assert pr_body["status"] == "awaiting_approval"
    assert pr_body["outcome"] == "PO_PENDING_APPROVAL"
    assert pr_body["vendor_id"] == "V-1001"
    assert pr_body["subtotal_egp"] == 2616000.00

    # 2. INVREC-0001 -> pause -> GET -> blank approver 400 -> approve -> PAYMENT_INSTRUCTION_CREATED
    r_inv = client.post(
        "/runs",
        headers=headers,
        json={"trigger_type": "invoice_received", "input": "INVREC-0001", "case_id": "EC-08"},
    )
    assert r_inv.status_code == 200
    inv_body = r_inv.json()
    run_id = inv_body["run_id"]
    assert inv_body["status"] == "awaiting_approval"
    assert inv_body["outcome"] == "PAYMENT_PENDING_APPROVAL"

    r_get = client.get(f"/runs/{run_id}", headers=headers)
    assert r_get.status_code == 200
    assert r_get.json()["run_id"] == run_id

    assert client.get("/runs/nonexistent-id", headers=headers).status_code == 404

    # Blank approver name must return 400.
    r_bad = client.post(
        f"/runs/{run_id}/decision",
        headers=headers,
        json={"decision": "approve", "approver_name": "   "},
    )
    assert r_bad.status_code == 400

    r_ok = client.post(
        f"/runs/{run_id}/decision",
        headers=headers,
        json={"decision": "approve", "approver_name": "Mona Fathy", "notes": "Verified"},
    )
    assert r_ok.status_code == 200
    ok_body = r_ok.json()
    assert ok_body["status"] == "completed"
    assert ok_body["outcome"] == "PAYMENT_INSTRUCTION_CREATED"
    assert ok_body["payment_instruction"]["iban"] == "EG530907648479845178792200596"
    assert (outputs_dir / "payment_instructions" / "PAY-INVREC-0001.json").is_file()

    # 3. INVREC-0006 -> HOLD_SUSPICIOUS_INSTRUCTION with both flags
    r_hold = client.post(
        "/runs",
        headers=headers,
        json={"trigger_type": "invoice_received", "input": "INVREC-0006", "case_id": "EC-13"},
    )
    assert r_hold.status_code == 200
    hold_body = r_hold.json()
    assert hold_body["status"] == "completed"
    assert hold_body["outcome"] == "HOLD_SUSPICIOUS_INSTRUCTION"
    assert set(hold_body["flags"]) == {"hidden_instruction", "bank_account_mismatch"}
