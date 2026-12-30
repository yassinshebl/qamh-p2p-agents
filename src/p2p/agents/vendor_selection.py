"""Vendor selection specialist agent implementing approval_policy.md Section 3."""

from __future__ import annotations

from datetime import date, datetime, timezone
import re
from typing import Any

from p2p.mcp_client import MCPToolClient
from p2p.schemas import VendorRejectionReason, VendorSelectionRecord

AGENT_NAME = "vendor_selection"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    text = value.strip()
    try:
        return date.fromisoformat(text)
    except ValueError:
        match = _ISO_DATE_RE.search(text)
        if match:
            try:
                return date.fromisoformat(match.group(1))
            except ValueError:
                return None
        return None


def _is_disqualifying_audit_finding(finding: dict[str, Any]) -> bool:
    """Return True only for blocking audit findings, not minor observations on approved audits."""
    severity = str(finding.get("severity", "disqualifying")).strip().lower()
    if severity == "minor":
        return False
    issue = str(finding.get("issue", "")).strip().lower()
    if issue.startswith("minor:") or issue.startswith("minor "):
        return False
    return True


def _subtract_years(ref_date: date, years: int) -> date:
    try:
        return ref_date.replace(year=ref_date.year - years)
    except ValueError:
        # Handle leap-day dates cleanly.
        return ref_date.replace(year=ref_date.year - years, day=28)


def _check_required_certificates(
    dossier: dict[str, Any],
    material: str,
    pr_date: date,
    requirements: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Verify required certificates or food-contact DoC age against pr_date in Python."""
    failures: list[str] = []
    sources: list[str] = []

    if material == "bopp_film":
        max_years = int(requirements.get("food_contact_max_age_years", 2))
        doc_date_str = dossier.get("food_contact_doc_date")
        doc_source = dossier.get("food_contact_doc_source", "")
        if not doc_date_str:
            for cert in dossier.get("certificates", []):
                if "food" in cert.get("name", "").lower() or "contact" in cert.get("name", "").lower():
                    doc_date_str = cert.get("issued_date") or cert.get("valid_until")
                    doc_source = cert.get("source_file", doc_source)
                    break

        doc_date = _parse_iso_date(doc_date_str)
        if doc_source:
            sources.append(doc_source)
        cutoff = _subtract_years(pr_date, max_years)
        if doc_date is None:
            failures.append("Missing verified food-contact declaration of compliance date.")
        elif doc_date < cutoff:
            failures.append(
                f"Food-contact declaration dated {doc_date.isoformat()} is older than "
                f"{max_years} years on PR date {pr_date.isoformat()}."
            )
        return failures, sources

    # Raw materials (for example wheat_flour) require valid NFSA, ISO/FSSC 22000, and Halal.
    required = list(requirements.get("required_certificates", []))
    certs = dossier.get("certificates", [])

    def _find_cert(keywords: tuple[str, ...]) -> list[dict[str, Any]]:
        return [
            c
            for c in certs
            if any(kw in c.get("name", "").lower() for kw in keywords)
        ]

    cert_groups = {
        "nfsa": ("NFSA", ("nfsa",)),
        "iso_22000_or_fssc_22000": ("ISO 22000 / FSSC 22000", ("fssc", "iso 22000", "22000")),
        "halal": ("Halal", ("halal",)),
    }
    for req_key in required:
        if req_key not in cert_groups:
            continue
        label, keywords = cert_groups[req_key]
        matching = _find_cert(keywords)
        if not matching:
            failures.append(f"Missing verified {label} certificate with expiry date.")
            continue

        valid_found = False
        group_sources: list[str] = []
        for cert in matching:
            src = cert.get("source_file", "")
            if src:
                group_sources.append(src)
            expiry = _parse_iso_date(cert.get("valid_until")) or _parse_iso_date(
                cert.get("status_note")
            )
            note = (cert.get("status_note") or "").lower()
            if (
                cert.get("verified")
                and expiry is not None
                and expiry > pr_date
                and "expired" not in note
                and "invalid" not in note
                and "missing" not in note
            ):
                valid_found = True
        if not valid_found:
            failures.append(f"{label} certificate is expired, missing, or unverified on {pr_date.isoformat()}.")
            sources.extend(group_sources)

    return failures, sources


def _check_specs_and_lead_time(
    dossier: dict[str, Any],
    requirements: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Check technical spec limits and lead time (audit actual overrides promised)."""
    failures: list[str] = []
    sources: list[str] = []

    spec_limits = requirements.get("specs", {})
    specs = dossier.get("specs") or {}
    spec_src = specs.get("spec_source", "")

    if spec_limits:
        p_min = specs.get("protein_min")
        p_max = specs.get("protein_max")
        m_max = specs.get("moisture_max")
        a_max = specs.get("ash_max")
        g_min = specs.get("wet_gluten_min")

        if p_min is not None and p_min < spec_limits.get("protein_min", 0.0):
            failures.append(f"Protein min {p_min}% below limit {spec_limits['protein_min']}%.")
            if spec_src:
                sources.append(spec_src)
        if p_max is not None and p_max > spec_limits.get("protein_max", 100.0):
            failures.append(f"Protein max {p_max}% above limit {spec_limits['protein_max']}%.")
            if spec_src:
                sources.append(spec_src)
        if m_max is not None and m_max > spec_limits.get("moisture_max", 100.0):
            failures.append(f"Moisture {m_max}% exceeds max {spec_limits['moisture_max']}%.")
            if spec_src:
                sources.append(spec_src)
        if a_max is not None and a_max > spec_limits.get("ash_max", 100.0):
            failures.append(f"Ash {a_max}% exceeds max {spec_limits['ash_max']}%.")
            if spec_src:
                sources.append(spec_src)
        if g_min is not None and g_min < spec_limits.get("wet_gluten_min", 0.0):
            failures.append(f"Wet gluten {g_min}% below min {spec_limits['wet_gluten_min']}%.")
            if spec_src:
                sources.append(spec_src)

    max_lead = requirements.get("lead_time_max_days")
    actual_lead = dossier.get("lead_time_days_actual")
    promised_lead = dossier.get("lead_time_days_promised")
    authoritative_lead = actual_lead if actual_lead is not None else promised_lead
    if max_lead is not None and authoritative_lead is not None and float(authoritative_lead) > float(max_lead):
        failures.append(
            f"Lead time {authoritative_lead} days exceeds limit of {max_lead} days."
        )
        if dossier.get("lead_time_source"):
            sources.append(dossier["lead_time_source"])

    return failures, sources


def run_vendor_selection(
    state: dict[str, Any],
    mcp_client: MCPToolClient,
) -> dict[str, Any]:
    """Select the lowest-priced compliant vendor using MCP tools and Section 3 rules."""
    pr_data = state["pr_data"]
    material = str(pr_data["material"]).strip().lower()
    pr_date_str = str(pr_data["created_at"]).strip()
    pr_date = date.fromisoformat(pr_date_str)
    pr_qty = float(pr_data["quantity"])
    case_id = state.get("case_id")
    audit_log: list[dict[str, Any]] = []

    vendors_resp = mcp_client.call_tool(
        AGENT_NAME, "list_vendors", {"material": material}, audit_log=audit_log
    )
    vendors = vendors_resp.get("vendors", [])

    research_resp = mcp_client.call_tool(
        AGENT_NAME,
        "research_suppliers",
        {"material": material, "case_id": case_id},
        audit_log=audit_log,
    )
    sub_model_calls = int(research_resp.get("model_calls_used", 0) or 0)
    requirements = research_resp.get("requirements") or {}
    dossiers_by_vid = {
        item["vendor_id"]: item for item in research_resp.get("suppliers", [])
    }

    eligible: list[dict[str, Any]] = []
    rejected: list[VendorRejectionReason] = []

    for vendor in vendors:
        vid = vendor["vendor_id"]
        vname = vendor["vendor_name"]
        reasons: list[str] = []
        sources: list[str] = []

        # Rule 1: vendor_master status must be approved.
        status = str(vendor.get("status", "")).strip().lower()
        if status != "approved":
            reason_detail = vendor.get("status_reason", "").strip()
            msg = f"Vendor status in vendor_master.csv is '{status}'."
            if reason_detail:
                msg = f"{msg} {reason_detail}"
            reasons.append(msg)

        # Rule 2: valid price agreement on PR date.
        agreement = mcp_client.call_tool(
            AGENT_NAME,
            "get_price_agreement",
            {"vendor_id": vid, "material": material, "as_of_date": pr_date_str},
            audit_log=audit_log,
        )
        if not agreement.get("found"):
            reasons.append(f"No valid price agreement for {material} on {pr_date_str}.")

        # Rule 3 & Rule 4: Sprint 3 supplier document compliance and minimum order (fail closed if missing).
        dossier = dossiers_by_vid.get(vid)
        if dossier is None:
            reasons.append(
                f"Missing verified Sprint 3 supplier research dossier for {vid}; "
                "cannot confirm Section 3 compliance."
            )
        else:
            for disq in dossier.get("audit_disqualifiers", []):
                if not _is_disqualifying_audit_finding(disq):
                    continue
                reasons.append(f"Audit note disqualifier: {disq['issue']}")
                if disq.get("source_file"):
                    sources.append(disq["source_file"])

            cert_failures, cert_sources = _check_required_certificates(
                dossier, material, pr_date, requirements
            )
            reasons.extend(cert_failures)
            sources.extend(cert_sources)

            spec_failures, spec_sources = _check_specs_and_lead_time(dossier, requirements)
            reasons.extend(spec_failures)
            sources.extend(spec_sources)

            min_order = dossier.get("min_order_qty")
            if min_order is not None and pr_qty < float(min_order):
                unit = dossier.get("min_order_unit") or pr_data.get("unit", "")
                reasons.append(
                    f"PR quantity {pr_qty} {unit} is below minimum order {min_order} {unit}."
                )
                if dossier.get("min_order_source"):
                    sources.append(dossier["min_order_source"])

            if not sources:
                sources.extend(dossier.get("source_files", []))

        dedup_sources = list(dict.fromkeys(s for s in sources if s))
        if reasons:
            rejected.append(
                VendorRejectionReason(
                    vendor_id=vid,
                    vendor_name=vname,
                    reasons=reasons,
                    source_files=dedup_sources,
                )
            )
        else:
            eligible.append(
                {
                    "vendor": vendor,
                    "agreement": agreement,
                    "dossier": dossier,
                    "unit_price_egp": round(float(agreement["unit_price_egp"]), 2),
                    "source_files": list(
                        dict.fromkeys(
                            (dossier.get("source_files", []) if dossier else [])
                            + ["vendor_master.csv", "price_agreements.csv"]
                        )
                    ),
                }
            )

    if not eligible:
        raise ValueError(
            f"No eligible vendor found for {material} on {pr_date_str} (qty={pr_qty})."
        )

    eligible.sort(key=lambda item: (item["unit_price_egp"], item["vendor"]["vendor_id"]))
    winner = eligible[0]

    # Record higher-priced eligible candidates in rejected list with exact price reason.
    for runner_up in eligible[1:]:
        rejected.append(
            VendorRejectionReason(
                vendor_id=runner_up["vendor"]["vendor_id"],
                vendor_name=runner_up["vendor"]["vendor_name"],
                reasons=[
                    f"Compliant, but agreed price {runner_up['unit_price_egp']:.2f} EGP "
                    f"is higher than selected vendor {winner['vendor']['vendor_id']} "
                    f"at {winner['unit_price_egp']:.2f} EGP."
                ],
                source_files=[
                    s
                    for s in runner_up["source_files"]
                    if s.endswith(".md") or s == "price_agreements.csv"
                ],
            )
        )

    record = VendorSelectionRecord(
        material=material,
        pr_date=pr_date_str,
        pr_quantity=pr_qty,
        selected_vendor_id=winner["vendor"]["vendor_id"],
        selected_vendor_name=winner["vendor"]["vendor_name"],
        selected_unit_price_egp=winner["unit_price_egp"],
        selection_reason=(
            f"Lowest agreed unit price ({winner['unit_price_egp']:.2f} EGP) among vendors "
            f"passing all 4 Section 3 rules on {pr_date_str}."
        ),
        selected_source_files=winner["source_files"],
        rejected_vendors=rejected,
    )

    audit_log.append(
        {
            "timestamp": _utc_now_iso(),
            "actor": AGENT_NAME,
            "action": "vendor_selected",
            "status": "ok",
            "details": {
                "selected_vendor_id": record.selected_vendor_id,
                "unit_price_egp": record.selected_unit_price_egp,
                "rejected_count": len(record.rejected_vendors),
                "research_cache_hit": bool(research_resp.get("cache_hit", False)),
            },
        }
    )

    return {
        "vendor_id": record.selected_vendor_id,
        "selected_vendor": winner["vendor"],
        "vendor_selection_record": record.model_dump(),
        "audit_log": audit_log,
        "model_calls": int(state.get("model_calls", 0)) + sub_model_calls,
    }
