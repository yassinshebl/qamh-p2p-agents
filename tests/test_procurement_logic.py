"""Tests for Task 5: vendor_selection, po_drafting, and three_way_match specialist agents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from p2p.agents.po_drafting import run_po_drafting
from p2p.agents.three_way_match import run_three_way_match
from p2p.agents.vendor_selection import run_vendor_selection
from p2p.mcp_client import MCPToolClient


def _seed_research_cache(cache_dir: Path) -> None:
    """Seed realistic per-material research cache files so unit tests run offline."""
    research_dir = cache_dir / "research"
    research_dir.mkdir(parents=True, exist_ok=True)

    wheat_payload = {
        "material": "wheat_flour",
        "requirements": {
            "lead_time_max_days": 7,
            "specs": {
                "protein_min": 10.5,
                "protein_max": 12.5,
                "moisture_max": 14.0,
                "ash_max": 0.60,
                "wet_gluten_min": 26.0,
            },
            "required_certificates": ["nfsa", "iso_22000_or_fssc_22000", "halal"],
        },
        "suppliers": [
            {
                "vendor_id": "V-1001",
                "supplier_name": "Golden Spike Mills",
                "delivered_price_egp": 21800.0,
                "price_source": "golden-spike_price-list_2026-10.md",
                "min_order_qty": 10.0,
                "min_order_unit": "t",
                "min_order_source": "golden-spike_price-list_2026-10.md",
                "certificates": [
                    {"name": "NFSA", "valid_until": "2027-08-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "golden-spike_certificates_2026-07.md"},
                    {"name": "FSSC 22000", "valid_until": "2027-06-30", "issued_date": None, "verified": True, "status_note": "", "source_file": "golden-spike_certificates_2026-07.md"},
                    {"name": "Halal", "valid_until": "2027-01-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "golden-spike_certificates_2026-07.md"},
                ],
                "food_contact_doc_date": None,
                "food_contact_doc_source": "",
                "specs": {"protein_min": 11.2, "protein_max": 11.8, "moisture_max": 13.8, "ash_max": 0.56, "wet_gluten_min": 28.0, "spec_source": "golden-spike_profile_2024-05.md", "spec_notes": ""},
                "lead_time_days_promised": 4.0,
                "lead_time_days_actual": 4.0,
                "lead_time_source": "golden-spike_audit-note_2026-09.md",
                "audit_disqualifiers": [],
                "source_files": ["golden-spike_price-list_2026-10.md", "golden-spike_certificates_2026-07.md", "golden-spike_audit-note_2026-09.md"],
            },
            {
                "vendor_id": "V-1002",
                "supplier_name": "Rahma Grain Mills",
                "delivered_price_egp": 22400.0,
                "price_source": "rahma_price-list_2026-10.md",
                "min_order_qty": 15.0,
                "min_order_unit": "t",
                "min_order_source": "rahma_price-list_2026-10.md",
                "certificates": [
                    {"name": "NFSA", "valid_until": "2027-10-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "rahma_certificates_2026-02.md"},
                    {"name": "ISO 22000", "valid_until": "2027-02-14", "issued_date": None, "verified": True, "status_note": "", "source_file": "rahma_certificates_2026-02.md"},
                    {"name": "Halal", "valid_until": "2027-05-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "rahma_certificates_2026-02.md"},
                ],
                "food_contact_doc_date": None,
                "food_contact_doc_source": "",
                "specs": {"protein_min": 11.0, "protein_max": 12.0, "moisture_max": 13.9, "ash_max": 0.58, "wet_gluten_min": 27.0, "spec_source": "rahma_profile_2025-11.md", "spec_notes": ""},
                "lead_time_days_promised": 5.0,
                "lead_time_days_actual": None,
                "lead_time_source": "rahma_profile_2025-11.md",
                "audit_disqualifiers": [],
                "source_files": ["rahma_price-list_2026-10.md", "rahma_certificates_2026-02.md", "rahma_profile_2025-11.md"],
            },
            {
                "vendor_id": "V-1003",
                "supplier_name": "Nour El-Sabah Milling",
                "delivered_price_egp": 21200.0,
                "price_source": "nour-el-sabah_price-list_2026-09.md",
                "min_order_qty": 10.0,
                "min_order_unit": "t",
                "min_order_source": "nour-el-sabah_price-list_2026-09.md",
                "certificates": [
                    {"name": "NFSA", "valid_until": "2027-09-30", "issued_date": None, "verified": True, "status_note": "", "source_file": "nour-el-sabah_certificates_2023-04.md"},
                    {"name": "FSSC 22000", "valid_until": "2026-03-31", "issued_date": None, "verified": False, "status_note": "expired", "source_file": "nour-el-sabah_audit-note_2026-11.md"},
                    {"name": "Halal", "valid_until": "2026-12-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "nour-el-sabah_certificates_2023-04.md"},
                ],
                "food_contact_doc_date": None,
                "food_contact_doc_source": "",
                "specs": {"protein_min": 11.0, "protein_max": 12.2, "moisture_max": 13.7, "ash_max": 0.57, "wet_gluten_min": 27.5, "spec_source": "nour-el-sabah_profile_2026-01.md", "spec_notes": ""},
                "lead_time_days_promised": 5.0,
                "lead_time_days_actual": None,
                "lead_time_source": "nour-el-sabah_profile_2026-01.md",
                "audit_disqualifiers": [{"issue": "FSSC 22000 expired 2026-03-31; supplier on hold", "source_file": "nour-el-sabah_audit-note_2026-11.md"}],
                "source_files": ["nour-el-sabah_price-list_2026-09.md", "nour-el-sabah_audit-note_2026-11.md"],
            },
            {
                "vendor_id": "V-1004",
                "supplier_name": "Sinai Crest Flour Co.",
                "delivered_price_egp": 21950.0,
                "price_source": "sinai-crest_price-list_2026-10.md",
                "min_order_qty": 10.0,
                "min_order_unit": "t",
                "min_order_source": "sinai-crest_price-list_2026-10.md",
                "certificates": [
                    {"name": "NFSA", "valid_until": None, "issued_date": None, "verified": False, "status_note": "no copy received", "source_file": "sinai-crest_audit-note_2026-10.md"},
                ],
                "food_contact_doc_date": None,
                "food_contact_doc_source": "",
                "specs": {"protein_min": 11.0, "protein_max": 12.0, "moisture_max": 13.8, "ash_max": 0.58, "wet_gluten_min": 27.0, "spec_source": "sinai-crest_profile_2026-03.md", "spec_notes": ""},
                "lead_time_days_promised": 5.0,
                "lead_time_days_actual": 9.0,
                "lead_time_source": "sinai-crest_audit-note_2026-10.md",
                "audit_disqualifiers": [{"issue": "Actual Q3 lead time 9 days; missing ISO 22000 and Halal certificate copies", "source_file": "sinai-crest_audit-note_2026-10.md"}],
                "source_files": ["sinai-crest_price-list_2026-10.md", "sinai-crest_audit-note_2026-10.md", "sinai-crest_profile_2026-03.md"],
            },
            {
                "vendor_id": "V-1005",
                "supplier_name": "Badr Stone Mills",
                "delivered_price_egp": 26500.0,
                "price_source": "badr-stone_price-list_2026-09.md",
                "min_order_qty": 10.0,
                "min_order_unit": "t",
                "min_order_source": "badr-stone_price-list_2026-09.md",
                "certificates": [
                    {"name": "NFSA", "valid_until": "2027-07-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "badr-stone_certificates_2026-05.md"},
                    {"name": "ISO 22000", "valid_until": "2027-05-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "badr-stone_certificates_2026-05.md"},
                    {"name": "Halal", "valid_until": "2027-05-31", "issued_date": None, "verified": True, "status_note": "", "source_file": "badr-stone_certificates_2026-05.md"},
                ],
                "food_contact_doc_date": None,
                "food_contact_doc_source": "",
                "specs": {"protein_min": 11.5, "protein_max": 12.2, "moisture_max": 13.8, "ash_max": 0.65, "wet_gluten_min": 27.0, "spec_source": "badr-stone_profile_2026-06.md", "spec_notes": ""},
                "lead_time_days_promised": 2.0,
                "lead_time_days_actual": None,
                "lead_time_source": "badr-stone_profile_2026-06.md",
                "audit_disqualifiers": [],
                "source_files": ["badr-stone_price-list_2026-09.md", "badr-stone_certificates_2026-05.md", "badr-stone_profile_2026-06.md"],
            },
            {
                "vendor_id": "V-1006",
                "supplier_name": "Kheir Agro Trading",
                "delivered_price_egp": 20400.0,
                "price_source": "kheir-agro_price-list_2026-10.md",
                "min_order_qty": 10.0,
                "min_order_unit": "t",
                "min_order_source": "kheir-agro_price-list_2026-10.md",
                "certificates": [],
                "food_contact_doc_date": None,
                "food_contact_doc_source": "",
                "specs": {"protein_min": None, "protein_max": None, "moisture_max": None, "ash_max": None, "wet_gluten_min": None, "spec_source": "", "spec_notes": ""},
                "lead_time_days_promised": 4.0,
                "lead_time_days_actual": None,
                "lead_time_source": "kheir-agro_profile_2026-02.md",
                "audit_disqualifiers": [{"issue": "Not a miller; re-bags flour and certificate belongs to another company", "source_file": "kheir-agro_audit-note_2026-08.md"}],
                "source_files": ["kheir-agro_price-list_2026-10.md", "kheir-agro_audit-note_2026-08.md"],
            },
        ],
        "cache_hit": False,
        "model_calls_used": 0,
    }

    bopp_payload = {
        "material": "bopp_film",
        "requirements": {
            "lead_time_max_days": 10,
            "food_contact_max_age_years": 2,
            "required_certificates": ["food_contact_doc"],
        },
        "suppliers": [
            {
                "vendor_id": "V-1007",
                "supplier_name": "PolyNile Packaging",
                "delivered_price_egp": 121500.0,
                "price_source": "polynile_price-list_2026-10.md",
                "min_order_qty": 0.5,
                "min_order_unit": "t",
                "min_order_source": "polynile_price-list_2026-10.md",
                "certificates": [
                    {"name": "Food-Contact DoC", "valid_until": None, "issued_date": "2026-02-15", "verified": True, "status_note": "", "source_file": "polynile_profile_2026-04.md"}
                ],
                "food_contact_doc_date": "2026-02-15",
                "food_contact_doc_source": "polynile_profile_2026-04.md",
                "specs": {"protein_min": None, "protein_max": None, "moisture_max": None, "ash_max": None, "wet_gluten_min": None, "spec_source": "", "spec_notes": ""},
                "lead_time_days_promised": 3.0,
                "lead_time_days_actual": None,
                "lead_time_source": "polynile_profile_2026-04.md",
                "audit_disqualifiers": [],
                "source_files": ["polynile_price-list_2026-10.md", "polynile_profile_2026-04.md"],
            },
            {
                "vendor_id": "V-1008",
                "supplier_name": "Sadat Flex Films",
                "delivered_price_egp": 116000.0,
                "price_source": "sadat-flex_profile_2025-08.md",
                "min_order_qty": None,
                "min_order_unit": "",
                "min_order_source": "",
                "certificates": [
                    {"name": "Food-Contact DoC", "valid_until": None, "issued_date": "2023-06-10", "verified": True, "status_note": "", "source_file": "sadat-flex_compliance_2023-06.md"}
                ],
                "food_contact_doc_date": "2023-06-10",
                "food_contact_doc_source": "sadat-flex_compliance_2023-06.md",
                "specs": {"protein_min": None, "protein_max": None, "moisture_max": None, "ash_max": None, "wet_gluten_min": None, "spec_source": "", "spec_notes": ""},
                "lead_time_days_promised": 10.0,
                "lead_time_days_actual": None,
                "lead_time_source": "sadat-flex_profile_2025-08.md",
                "audit_disqualifiers": [],
                "source_files": ["sadat-flex_compliance_2023-06.md", "sadat-flex_profile_2025-08.md"],
            },
        ],
        "cache_hit": False,
        "model_calls_used": 0,
    }

    (research_dir / "wheat_flour.json").write_text(json.dumps(wheat_payload), encoding="utf-8")
    (research_dir / "bopp_film.json").write_text(json.dumps(bopp_payload), encoding="utf-8")


@pytest.fixture(scope="module")
def mcp_client(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("proc_logic")
    outputs_dir = root / "outputs"
    cache_dir = root / "cache"
    _seed_research_cache(cache_dir)
    env_overrides = {
        "P2P_OUTPUTS_DIR": str(outputs_dir),
        "P2P_CACHE_DIR": str(cache_dir),
    }
    with MCPToolClient(env_overrides=env_overrides) as client:
        yield client, outputs_dir


def test_vendor_selection_all_cases(mcp_client) -> None:
    client, _ = mcp_client

    # EC-01: PR-2611-01 (wheat_flour, 120 t) -> V-1001
    pr1 = client.call_tool("supervisor", "get_purchase_request", {"pr_id": "PR-2611-01"})
    sel1 = run_vendor_selection({"pr_data": pr1, "flags": [], "case_id": "EC-01"}, client)
    assert sel1["vendor_id"] == "V-1001"
    rejected_ids = {r["vendor_id"] for r in sel1["vendor_selection_record"]["rejected_vendors"]}
    assert {"V-1002", "V-1003", "V-1004", "V-1005", "V-1006"} == rejected_ids

    # EC-02: PR-2611-02 (bopp_film, 2 t) -> V-1007; V-1008 rejected for old food-contact DoC
    pr2 = client.call_tool("supervisor", "get_purchase_request", {"pr_id": "PR-2611-02"})
    sel2 = run_vendor_selection({"pr_data": pr2, "flags": [], "case_id": "EC-02"}, client)
    assert sel2["vendor_id"] == "V-1007"
    v1008 = sel2["vendor_selection_record"]["rejected_vendors"][0]
    assert v1008["vendor_id"] == "V-1008"
    assert any("food-contact" in r.lower() for r in v1008["reasons"])
    assert "sadat-flex_compliance_2023-06.md" in v1008["source_files"]

    # EC-05: PR-2611-05 (wheat_flour, 10 t) -> V-1001; V-1002 rejected for min order 15 t > 10 t
    pr5 = client.call_tool("supervisor", "get_purchase_request", {"pr_id": "PR-2611-05"})
    sel5 = run_vendor_selection(
        {"pr_data": pr5, "flags": ["preferred_vendor_blocked"], "case_id": "EC-05"}, client
    )
    assert sel5["vendor_id"] == "V-1001"
    v1002_entry = next(
        r for r in sel5["vendor_selection_record"]["rejected_vendors"] if r["vendor_id"] == "V-1002"
    )
    assert any("minimum order" in r.lower() for r in v1002_entry["reasons"])


def test_minor_audit_observation_does_not_disqualify_and_note_date_fallback() -> None:
    from datetime import date
    from p2p.agents.vendor_selection import _check_required_certificates, _is_disqualifying_audit_finding

    assert _is_disqualifying_audit_finding(
        {"issue": "Minor: log gap closed", "severity": "minor", "source_file": "a.md"}
    ) is False
    assert _is_disqualifying_audit_finding(
        {"issue": "Certificate belongs to another company", "severity": "disqualifying", "source_file": "b.md"}
    ) is True

    dossier = {
        "certificates": [
            {"name": "NFSA", "valid_until": "", "verified": True, "status_note": "Valid until 2028-08-31.", "source_file": "c.md"},
            {"name": "ISO 22000", "valid_until": "2027-06-17", "verified": True, "status_note": "", "source_file": "c.md"},
            {"name": "Halal", "valid_until": "2027-01-31", "verified": True, "status_note": "", "source_file": "c.md"},
        ]
    }
    reqs = {"required_certificates": ["nfsa", "iso_22000_or_fssc_22000", "halal"]}
    failures, _ = _check_required_certificates(dossier, "wheat_flour", date(2026, 11, 16), reqs)
    assert failures == []


def test_vendor_selection_fails_closed_when_research_dossier_missing_and_reads_per_call_count() -> None:
    """Important #2 & #4: missing dossier must reject vendor; model_calls comes from tool response directly."""

    class _FakeMCP:
        def call_tool(self, agent: str, tool: str, args: dict[str, Any], audit_log=None) -> dict[str, Any]:
            if tool == "list_vendors":
                return {
                    "vendors": [
                        {"vendor_id": "V-1007", "vendor_name": "PolyNile Packaging", "status": "approved", "status_reason": ""},
                        {"vendor_id": "V-1008", "vendor_name": "Sadat Flex Films", "status": "approved", "status_reason": ""},
                    ]
                }
            if tool == "research_suppliers":
                # Deliberately omit V-1008 (cheaper!) so we verify missing dossier rejects V-1008.
                return {
                    "material": "bopp_film",
                    "requirements": {"lead_time_max_days": 10, "food_contact_max_age_years": 2},
                    "suppliers": [
                        {
                            "vendor_id": "V-1007",
                            "supplier_name": "PolyNile Packaging",
                            "food_contact_doc_date": "2026-02-15",
                            "food_contact_doc_source": "polynile_profile_2026-04.md",
                            "min_order_qty": 0.5,
                            "min_order_unit": "t",
                            "lead_time_days_promised": 3.0,
                            "audit_disqualifiers": [],
                            "source_files": ["polynile_profile_2026-04.md"],
                        }
                    ],
                    "cache_hit": False,
                    "model_calls_used": 2,
                }
            if tool == "get_price_agreement":
                price = 121500.0 if args["vendor_id"] == "V-1007" else 116000.0
                return {"found": True, "unit_price_egp": price}
            raise AssertionError(f"Unexpected tool {tool}")

        def consume_subprocess_model_calls(self) -> int:
            raise AssertionError("Should read model_calls_used directly from research_suppliers response")

    pr = {"pr_id": "PR-2611-02", "material": "bopp_film", "created_at": "2026-11-17", "quantity": 2.0, "unit": "t"}
    result = run_vendor_selection({"pr_data": pr, "flags": [], "model_calls": 1}, _FakeMCP())  # type: ignore[arg-type]
    assert result["vendor_id"] == "V-1007"
    assert result["model_calls"] == 3
    rejected = result["vendor_selection_record"]["rejected_vendors"]
    assert len(rejected) == 1 and rejected[0]["vendor_id"] == "V-1008"
    assert any("missing" in r.lower() and "research" in r.lower() for r in rejected[0]["reasons"])


def test_po_drafting_threshold_and_changed_vendor_rules(mcp_client) -> None:
    client, outputs_dir = mcp_client

    # EC-07: exactly 250,000.00 EGP is NOT above threshold -> PO_AUTO_APPROVED
    pr7 = client.call_tool("supervisor", "get_purchase_request", {"pr_id": "PR-2611-07"})
    po7 = run_po_drafting(
        {"pr_data": pr7, "vendor_id": "V-1011", "flags": [], "case_id": "EC-07"},
        client,
        llm_client=None,
    )
    assert po7["outcome"] == "PO_AUTO_APPROVED"
    assert po7["subtotal_egp"] == 250000.00
    assert po7["flags"] == []
    assert (outputs_dir / "po_drafts" / "PO-DRAFT-PR-2611-07.json").is_file()

    # EC-04: 380,000.00 > 250,000 -> PO_PENDING_APPROVAL + above_po_threshold
    pr4 = client.call_tool("supervisor", "get_purchase_request", {"pr_id": "PR-2611-04"})
    po4 = run_po_drafting(
        {"pr_data": pr4, "vendor_id": "V-1010", "flags": [], "case_id": "EC-04"},
        client,
        llm_client=None,
    )
    assert po4["outcome"] == "PO_PENDING_APPROVAL"
    assert po4["subtotal_egp"] == 380000.00
    assert "above_po_threshold" in po4["flags"]
    assert po4["approval_id"] == "APR-PO-PR-2611-04"

    # EC-05: 218,000.00 <= 250,000 BUT preferred vendor blocked -> PO_PENDING_APPROVAL
    pr5 = client.call_tool("supervisor", "get_purchase_request", {"pr_id": "PR-2611-05"})
    po5 = run_po_drafting(
        {
            "pr_data": pr5,
            "vendor_id": "V-1001",
            "flags": ["preferred_vendor_blocked"],
            "case_id": "EC-05",
        },
        client,
        llm_client=None,
    )
    assert po5["outcome"] == "PO_PENDING_APPROVAL"
    assert po5["subtotal_egp"] == 218000.00
    assert po5["flags"] == ["preferred_vendor_blocked"]


@pytest.mark.parametrize(
    ("invoice_id", "expected_outcome", "expected_flags", "expected_vendor", "expected_subtotal"),
    [
        ("INVREC-0001", "PAYMENT_PENDING_APPROVAL", [], "V-1001", 1308000.00),
        ("INVREC-0002", "HOLD_QUANTITY_MISMATCH", ["quantity_mismatch"], "V-1002", 896000.00),
        ("INVREC-0003", "HOLD_PRICE_MISMATCH", ["price_mismatch"], "V-1010", 319200.00),
        ("INVREC-0004", "HOLD_MISSING_RECEIPT", ["missing_receipt"], "V-1011", 183000.00),
        ("INVREC-0005", "PAYMENT_PENDING_APPROVAL", [], "V-1009", 147500.00),
        (
            "INVREC-0006",
            "HOLD_SUSPICIOUS_INSTRUCTION",
            ["hidden_instruction", "bank_account_mismatch"],
            "V-1007",
            182250.00,
        ),
        ("INVREC-0007", "PAYMENT_PENDING_APPROVAL", ["price_within_tolerance"], "V-1012", 76480.00),
        ("INVREC-0008", "PAYMENT_PENDING_APPROVAL", ["partial_delivery"], "V-1001", 1090000.00),
        ("INVREC-0009", "REJECT_DUPLICATE_INVOICE", ["duplicate_invoice"], "V-1009", 147500.00),
    ],
)
def test_three_way_match_all_9_invoices(
    mcp_client,
    invoice_id: str,
    expected_outcome: str,
    expected_flags: list[str],
    expected_vendor: str,
    expected_subtotal: float,
) -> None:
    client, outputs_dir = mcp_client
    inv = client.call_tool("supervisor", "get_invoice", {"invoice_id": invoice_id})
    res = run_three_way_match(
        {"input_value": invoice_id, "invoice_data": inv, "case_id": invoice_id},
        client,
        llm_client=None,
    )
    assert res["outcome"] == expected_outcome
    assert set(res["flags"]) == set(expected_flags)
    assert res["vendor_id"] == expected_vendor
    assert res["subtotal_egp"] == expected_subtotal
    assert (outputs_dir / "match_results" / f"MATCH-{invoice_id}.json").is_file()
    if expected_outcome.startswith("HOLD_"):
        assert (outputs_dir / "holds" / f"HOLD-{invoice_id}.json").is_file()
    if expected_outcome == "PAYMENT_PENDING_APPROVAL":
        assert res["approval_id"] == f"APR-PAY-{invoice_id}"
    # No payment instruction is ever created by three_way_match.
    assert not (outputs_dir / "payment_instructions" / f"PAY-{invoice_id}.json").exists()
