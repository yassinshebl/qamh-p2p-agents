"""Tests for Task 1: starter data parity, Sprint 1 validators, config, and strict schemas."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from pydantic import ValidationError

from p2p.config import get_settings
from p2p.schemas import PODraft, POLine
from p2p.validators import check_r2_tax_id, check_r4_iban, normalize_iban, normalize_tax_id


def test_starter_and_sprint3_data_files_present() -> None:
    settings = get_settings()
    expected_data_files = [
        "purchase_requests.json",
        "purchase_orders.json",
        "goods_receipts.json",
        "invoices.json",
        "vendor_master.csv",
        "price_agreements.csv",
        "approval_policy.md",
        "research_request.md",
    ]
    for name in expected_data_files:
        assert (settings.data_dir / name).is_file(), f"Missing data/{name}"

    supplier_docs = sorted((settings.data_dir / "supplier_docs").glob("*.md"))
    assert len(supplier_docs) == 25
    assert (settings.project_root / "eval" / "eval_cases.csv").is_file()


def test_all_vendor_master_ibans_and_tax_ids_valid() -> None:
    settings = get_settings()
    with (settings.data_dir / "vendor_master.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    assert len(rows) == 14
    for row in rows:
        assert check_r4_iban(row["iban"]) == [], f"Bad IBAN for {row['vendor_id']}"
        assert check_r2_tax_id(row["tax_registration_no"]) == [], f"Bad tax ID for {row['vendor_id']}"


def test_iban_and_tax_id_validation_rejects_bad_values() -> None:
    # Tamper one digit of a valid Egyptian IBAN so mod-97 fails
    assert check_r4_iban("EG530907648479845178792200597") == ["IBAN_INVALID"]
    assert check_r4_iban("EG123") == ["IBAN_INVALID"]
    assert normalize_iban("eg53 0907 6484 7984 5178 7922 0059 6") == "EG530907648479845178792200596"

    assert normalize_tax_id("682-838-052") == "682838052"
    assert check_r2_tax_id("682-838-05") == ["TAX_ID_INVALID"]


def test_po_draft_schema_forbids_extra_fields() -> None:
    line = POLine(
        line_no=1,
        material="carton",
        description="Outer carton, 12 packs, printed",
        quantity=20000,
        unit="pcs",
        unit_price_egp=12.50,
        line_total_egp=250000.00,
    )
    po = PODraft(
        po_id="PO-DRAFT-PR-2611-07",
        pr_id="PR-2611-07",
        vendor_id="V-1011",
        vendor_name="Obour Carton Industries",
        po_date="2026-11-19",
        payment_terms_days=45,
        lines=[line],
        subtotal_egp=250000.00,
        vat_egp=35000.00,
        total_egp=285000.00,
        status="auto_approved",
        outcome="PO_AUTO_APPROVED",
        flags=[],
    )
    assert po.subtotal_egp == 250000.00

    with pytest.raises(ValidationError):
        PODraft(
            po_id="PO-DRAFT-PR-2611-07",
            pr_id="PR-2611-07",
            vendor_id="V-1011",
            vendor_name="Obour Carton Industries",
            po_date="2026-11-19",
            payment_terms_days=45,
            lines=[line],
            subtotal_egp=250000.00,
            vat_egp=35000.00,
            total_egp=285000.00,
            status="auto_approved",
            outcome="PO_AUTO_APPROVED",
            flags=[],
            unexpected_field="nope",  # type: ignore[call-arg]
        )
