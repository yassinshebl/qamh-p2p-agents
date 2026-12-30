"""Tests for Task 3: Sprint 3 Chroma ingestion, dynamic rules parser, extraction, and caching."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from p2p.config import get_settings
from p2p.research import (
    CertificateEvidence,
    MaterialResearchExtraction,
    SpecEvidence,
    SupplierResearchDossier,
    clear_research_cache,
    ingest_supplier_docs,
    parse_research_requirements,
    research_suppliers_for_material,
    retrieve_supplier_chunks,
)


class _StubLLMClient:
    """Fake LLMClient returning canned MaterialResearchExtraction while counting calls."""

    def __init__(self, extraction: MaterialResearchExtraction) -> None:
        self.extraction = extraction
        self.call_count = 0
        self.last_prompt = ""

    def invoke_structured(
        self,
        schema: type[Any],
        prompt: str,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        self.call_count += 1
        self.last_prompt = prompt
        return self.extraction


def test_ingest_supplier_docs_idempotent_and_filtered_retrieval(tmp_path: Path) -> None:
    settings = get_settings()
    chroma_dir = tmp_path / "chroma_test"

    count_1 = ingest_supplier_docs(
        docs_dir=settings.data_dir / "supplier_docs",
        persist_dir=chroma_dir,
    )
    count_2 = ingest_supplier_docs(
        docs_dir=settings.data_dir / "supplier_docs",
        persist_dir=chroma_dir,
    )
    assert count_1 == 74
    assert count_2 == 74

    chunks = retrieve_supplier_chunks(
        query="BOPP film food-contact declaration compliance price",
        material="bopp_film",
        k=4,
        persist_dir=chroma_dir,
    )
    assert len(chunks) == 4
    assert all(c["material"] == "bopp_film" for c in chunks)
    assert all(c["source_file"].endswith(".md") for c in chunks)


def test_parse_research_requirements_reads_exact_limits() -> None:
    settings = get_settings()
    reqs = parse_research_requirements(settings.data_dir / "research_request.md")

    assert reqs["wheat_flour"]["lead_time_max_days"] == 7
    assert reqs["wheat_flour"]["specs"]["protein_min"] == 10.5
    assert reqs["wheat_flour"]["specs"]["protein_max"] == 12.5
    assert reqs["wheat_flour"]["specs"]["moisture_max"] == 14.0
    assert reqs["wheat_flour"]["specs"]["ash_max"] == 0.60
    assert reqs["wheat_flour"]["specs"]["wet_gluten_min"] == 26.0
    assert "nfsa" in reqs["wheat_flour"]["required_certificates"]
    assert "halal" in reqs["wheat_flour"]["required_certificates"]

    assert reqs["bopp_film"]["lead_time_max_days"] == 10
    assert reqs["bopp_film"]["food_contact_max_age_years"] == 2


def test_research_suppliers_validates_citations_and_caches_per_material(tmp_path: Path) -> None:
    settings = get_settings()
    chroma_dir = tmp_path / "chroma_cache_test"
    cache_dir = tmp_path / "research_cache"
    clear_research_cache(cache_dir)

    fake_extraction = MaterialResearchExtraction(
        suppliers=[
            SupplierResearchDossier(
                vendor_id="V-1007",
                supplier_name="PolyNile Packaging",
                delivered_price_egp=121500.0,
                price_source="polynile_price-list_2026-10.md",
                min_order_qty=0.5,
                min_order_unit="t",
                min_order_source="polynile_price-list_2026-10.md",
                certificates=[
                    CertificateEvidence(
                        name="Food-Contact DoC",
                        issued_date="2026-02-15",
                        valid_until=None,
                        verified=True,
                        source_file="polynile_profile_2026-04.md",
                    )
                ],
                food_contact_doc_date="2026-02-15",
                food_contact_doc_source="polynile_profile_2026-04.md",
                specs=SpecEvidence(),
                lead_time_days_promised=3.0,
                lead_time_days_actual=None,
                lead_time_source="polynile_profile_2026-04.md",
                audit_disqualifiers=[],
                source_files=[
                    "polynile_price-list_2026-10.md",
                    "polynile_profile_2026-04.md",
                    "hallucinated_file_does_not_exist.md",
                ],
            )
        ]
    )
    stub = _StubLLMClient(fake_extraction)

    first = research_suppliers_for_material(
        material="bopp_film",
        llm_client=stub,
        case_id="EC-02",
        use_cache=True,
        docs_dir=settings.data_dir / "supplier_docs",
        request_path=settings.data_dir / "research_request.md",
        persist_dir=chroma_dir,
        cache_dir=cache_dir,
    )
    assert first["cache_hit"] is False
    assert first["model_calls_used"] == 1
    assert stub.call_count == 1
    # Hallucinated citation must be stripped by Python verification.
    v1007 = first["suppliers"][0]
    assert "hallucinated_file_does_not_exist.md" not in v1007["source_files"]
    assert "polynile_price-list_2026-10.md" in v1007["source_files"]

    # Second call for same material must hit cache with 0 LLM calls.
    second = research_suppliers_for_material(
        material="bopp_film",
        llm_client=stub,
        case_id="EC-02-repeat",
        use_cache=True,
        docs_dir=settings.data_dir / "supplier_docs",
        request_path=settings.data_dir / "research_request.md",
        persist_dir=chroma_dir,
        cache_dir=cache_dir,
    )
    assert second["cache_hit"] is True
    assert second["model_calls_used"] == 0
    assert stub.call_count == 1


def test_research_module_prompt_has_zero_dataset_leakage() -> None:
    src_path = Path(__file__).resolve().parents[1] / "src" / "p2p" / "research.py"
    text = src_path.read_text(encoding="utf-8")
    for leaked in (
        "Golden Spike",
        "Rahma",
        "Nour El-Sabah",
        "Sinai Crest",
        "Badr Stone",
        "Kheir Agro",
        "PolyNile",
        "Sadat Flex",
        "2026-03-31",
        "2023-06-10",
    ):
        assert leaked not in text, f"Dataset fact leaked into research.py: {leaked}"
