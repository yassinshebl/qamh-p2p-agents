"""Sprint 3 ChromaDB supplier document ingestion, dynamic rule parsing, and cached extraction."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Literal

import chromadb
from chromadb.config import Settings as ChromaSettings
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)
from pydantic import BaseModel, ConfigDict, Field

from p2p.config import get_settings
from p2p.llm import LLMClient
from p2p.validators import validate_safe_id

COLLECTION_NAME = "supplier_docs"

REQUIRED_METADATA_FIELDS = (
    "source_file",
    "supplier",
    "vendor_id",
    "material",
    "document_type",
    "document_date",
)

TABLE_FIELD_MAP = {
    "supplier": "supplier",
    "qamh vendor id": "vendor_id",
    "vendor id": "vendor_id",
    "material": "material",
    "document type": "document_type",
    "document date": "document_date",
}

_MEMORY_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


class CertificateEvidence(BaseModel):
    """One certificate or compliance record extracted from supplier documents."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        description="Certificate type, such as NFSA, ISO 22000, FSSC 22000, Halal, or Food-Contact DoC."
    )
    valid_until: str = Field(
        default="",
        description="Expiry or Valid-until date in YYYY-MM-DD copied verbatim from the certificate table or text; empty string ONLY if no expiry date is stated.",
    )
    issued_date: str = Field(
        default="",
        description="Issued date in YYYY-MM-DD if stated, else empty string.",
    )
    verified: bool = Field(
        default=False,
        description="True only if backed by a certificate summary or compliance document with a date, not contradicted by an audit note.",
    )
    status_note: str = Field(
        default="",
        description="Short note from the documents (for example expired, missing copy, or invalid).",
    )
    source_file: str = Field(
        description="Exact source_file name from the retrieved chunk header."
    )


class SpecEvidence(BaseModel):
    """Measured or declared technical specification numbers for a supplier."""

    model_config = ConfigDict(extra="forbid")

    protein_min: float | None = Field(default=None, description="Minimum protein percentage if stated.")
    protein_max: float | None = Field(default=None, description="Maximum protein percentage if stated.")
    moisture_max: float | None = Field(default=None, description="Maximum moisture percentage if stated.")
    ash_max: float | None = Field(default=None, description="Maximum ash percentage if stated.")
    wet_gluten_min: float | None = Field(default=None, description="Minimum wet gluten percentage if stated.")
    spec_source: str = Field(default="", description="Exact source_file for specification values.")
    spec_notes: str = Field(default="", description="Short summary of spec notes or audit findings.")


class AuditDisqualifier(BaseModel):
    """One adverse finding from an internal audit or call note."""

    model_config = ConfigDict(extra="forbid")

    issue: str = Field(description="Concise factual finding from an audit_note document.")
    severity: Literal["disqualifying", "minor"] = Field(
        default="disqualifying",
        description="Use 'disqualifying' ONLY for blocking compliance/fraud/on-hold/blocked/delivery-failure findings; use 'minor' for minor observations on an approved supplier audit.",
    )
    source_file: str = Field(description="Exact audit_note source_file name.")


class SupplierResearchDossier(BaseModel):
    """Structured dossier for one supplier synthesized from retrieved Chroma chunks."""

    model_config = ConfigDict(extra="forbid")

    vendor_id: str = Field(description="Exact vendor ID from chunk metadata, e.g. V-1001.")
    supplier_name: str = Field(description="Exact supplier name from chunk metadata.")
    delivered_price_egp: float | None = Field(
        default=None,
        description="Most recent delivered unit price in EGP for the primary requested product/packing.",
    )
    price_source: str = Field(default="", description="Exact source_file of the latest price list.")
    min_order_qty: float | None = Field(
        default=None,
        description="Minimum order quantity from the latest price list if stated, else null.",
    )
    min_order_unit: str = Field(default="", description="Unit for minimum order quantity (e.g. t, kg, pcs).")
    min_order_source: str = Field(default="", description="Exact source_file stating minimum order.")
    certificates: list[CertificateEvidence] = Field(default_factory=list)
    food_contact_doc_date: str = Field(
        default="",
        description="Issue date (YYYY-MM-DD) of the food-contact declaration of compliance if applicable, else empty string.",
    )
    food_contact_doc_source: str = Field(
        default="",
        description="Exact source_file giving the food-contact declaration date.",
    )
    specs: SpecEvidence = Field(default_factory=SpecEvidence)
    lead_time_days_promised: float | None = Field(
        default=None,
        description="Lead time in days stated in the supplier profile (use the upper bound if a range).",
    )
    lead_time_days_actual: float | None = Field(
        default=None,
        description="Actual lead time in days reported in an internal audit or call note, if any.",
    )
    lead_time_source: str = Field(
        default="",
        description="Exact source_file for the authoritative lead time (prefer audit_note over profile).",
    )
    audit_disqualifiers: list[AuditDisqualifier] = Field(default_factory=list)
    source_files: list[str] = Field(
        default_factory=list,
        description="All exact source_file names used for this supplier.",
    )


class MaterialResearchExtraction(BaseModel):
    """Structured extraction across all suppliers of one material."""

    model_config = ConfigDict(extra="forbid")

    suppliers: list[SupplierResearchDossier] = Field(default_factory=list)


def _get_chroma_client(persist_dir: Path) -> chromadb.ClientAPI:
    persist_dir.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(
        path=str(persist_dir),
        settings=ChromaSettings(anonymized_telemetry=False),
    )


def parse_metadata(markdown_text: str, source_file: str) -> dict[str, str]:
    """Read the 6 required metadata fields from the top markdown table."""
    metadata: dict[str, str] = {"source_file": source_file}
    in_table = False

    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line:
            if in_table:
                break
            continue

        if line.startswith("|") and line.endswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) < 2:
                continue
            key_lower = cells[0].lower()
            value = cells[1].strip()
            if key_lower == "field" and value.lower() == "value":
                in_table = True
                continue
            if re.fullmatch(r"-+", cells[0].replace(":", "").strip()):
                continue
            if in_table and key_lower in TABLE_FIELD_MAP:
                metadata[TABLE_FIELD_MAP[key_lower]] = value
        elif in_table:
            break

    missing = [field for field in REQUIRED_METADATA_FIELDS if not metadata.get(field)]
    if missing:
        raise ValueError(
            f"Missing metadata fields {missing} in document '{source_file}'."
        )
    return metadata


def _strip_top_metadata_table(markdown_text: str) -> str:
    """Remove the top Field/Value metadata table so chunks focus on body content."""
    lines = markdown_text.splitlines()
    cleaned: list[str] = []
    skipping_table = False
    table_done = False

    for line in lines:
        stripped = line.strip()
        if not table_done and stripped.startswith("|") and stripped.endswith("|"):
            cells = [cell.strip().lower() for cell in stripped.strip("|").split("|")]
            if len(cells) >= 2 and cells[0] == "field" and cells[1] == "value":
                skipping_table = True
                continue
        if skipping_table:
            if stripped.startswith("|") and stripped.endswith("|"):
                continue
            skipping_table = False
            table_done = True
            if not stripped:
                continue
        cleaned.append(line)

    return "\n".join(cleaned).strip()


def split_document(
    markdown_text: str,
    metadata: dict[str, str],
    chunk_size: int = 600,
    chunk_overlap: int = 100,
) -> list[dict[str, Any]]:
    """Split a markdown document by headings and then by character length."""
    body = _strip_top_metadata_table(markdown_text)

    header_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=[("#", "h1"), ("##", "h2"), ("###", "h3")],
        strip_headers=False,
    )
    header_docs = header_splitter.split_text(body)

    size_splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )

    context_prefix = (
        f"Supplier: {metadata['supplier']} ({metadata['vendor_id']}) | "
        f"Material: {metadata['material']} | "
        f"Type: {metadata['document_type']} | "
        f"Date: {metadata['document_date']} | "
        f"Source: {metadata['source_file']}"
    )

    chunks: list[dict[str, Any]] = []
    chunk_index = 0

    for doc in header_docs:
        section_text = doc.page_content.strip()
        if not section_text:
            continue
        section_lines = [ln.strip() for ln in section_text.splitlines() if ln.strip()]
        if len(section_lines) == 1 and section_lines[0].startswith("# "):
            continue

        for sub_text in size_splitter.split_text(section_text):
            clean_text = sub_text.strip()
            if not clean_text:
                continue
            chunk_id = f"{metadata['source_file']}::chunk_{chunk_index:03d}"
            chunk_index += 1
            chunks.append(
                {
                    "id": chunk_id,
                    "text": f"{context_prefix}\n{clean_text}",
                    "metadata": dict(metadata),
                }
            )

    return chunks


def ingest_supplier_docs(
    docs_dir: Path | None = None,
    persist_dir: Path | None = None,
    collection_name: str = COLLECTION_NAME,
    chunk_size: int = 600,
    chunk_overlap: int = 100,
    reset: bool = False,
) -> int:
    """Ingest all supplier markdown files into Chroma using local ONNX embeddings."""
    settings = get_settings()
    docs_path = Path(docs_dir or (settings.data_dir / "supplier_docs"))
    persist_path = Path(persist_dir or settings.chroma_dir)

    md_files = sorted(docs_path.glob("*.md"))
    if not md_files:
        raise FileNotFoundError(f"No markdown documents found in '{docs_path}'.")

    client = _get_chroma_client(persist_path)
    if reset:
        existing_names = [col.name for col in client.list_collections()]
        if collection_name in existing_names:
            client.delete_collection(name=collection_name)

    collection = client.get_or_create_collection(name=collection_name)

    ids: list[str] = []
    documents: list[str] = []
    metadatas: list[dict[str, str]] = []

    for md_file in md_files:
        text = md_file.read_text(encoding="utf-8")
        metadata = parse_metadata(text, md_file.name)
        for chunk in split_document(
            markdown_text=text,
            metadata=metadata,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        ):
            ids.append(chunk["id"])
            documents.append(chunk["text"])
            metadatas.append(chunk["metadata"])

    collection.upsert(ids=ids, documents=documents, metadatas=metadatas)
    return collection.count()


def retrieve_supplier_chunks(
    query: str,
    material: str,
    k: int = 4,
    persist_dir: Path | None = None,
    collection_name: str = COLLECTION_NAME,
) -> list[dict[str, Any]]:
    """Retrieve the top k chunks for one material from Chroma."""
    settings = get_settings()
    persist_path = Path(persist_dir or settings.chroma_dir)
    client = _get_chroma_client(persist_path)
    collection = client.get_collection(name=collection_name)

    results = collection.query(
        query_texts=[query],
        where={"material": material},
        n_results=k,
        include=["documents", "metadatas", "distances"],
    )

    documents = results.get("documents", [[]])[0]
    metadatas = results.get("metadatas", [[]])[0]
    distances = results.get("distances", [[]])[0]

    chunks: list[dict[str, Any]] = []
    for text, meta, distance in zip(documents, metadatas, distances):
        chunks.append(
            {
                "text": text,
                "source_file": meta["source_file"],
                "document_date": meta["document_date"],
                "supplier": meta["supplier"],
                "vendor_id": meta["vendor_id"],
                "material": meta["material"],
                "document_type": meta["document_type"],
                "distance": round(float(distance), 4),
            }
        )
    return chunks


def parse_research_requirements(request_path: Path | None = None) -> dict[str, Any]:
    """Dynamically parse procurement requirements from data/research_request.md."""
    settings = get_settings()
    path = Path(request_path or (settings.data_dir / "research_request.md"))
    text = path.read_text(encoding="utf-8")

    # Split into main wheat_flour section and second bopp_film section.
    sections = re.split(r"(?im)^##\s+Second question.*$", text, maxsplit=1)
    flour_text = sections[0]
    bopp_text = sections[1] if len(sections) > 1 else ""

    def _extract_float(pattern: str, body: str, default: float) -> float:
        m = re.search(pattern, body, re.IGNORECASE)
        return float(m.group(1)) if m else default

    protein_match = re.search(
        r"\|\s*Protein\s*\|\s*([0-9.]+)\s*-\s*([0-9.]+)\s*%", flour_text, re.IGNORECASE
    )
    protein_min = float(protein_match.group(1)) if protein_match else 10.5
    protein_max = float(protein_match.group(2)) if protein_match else 12.5
    moisture_max = _extract_float(r"\|\s*Moisture\s*\|\s*max\s*([0-9.]+)\s*%", flour_text, 14.0)
    ash_max = _extract_float(r"\|\s*Ash\s*\|\s*max\s*([0-9.]+)\s*%", flour_text, 0.60)
    wet_gluten_min = _extract_float(
        r"\|\s*Wet gluten\s*\|\s*min\s*([0-9.]+)\s*%", flour_text, 26.0
    )
    flour_lead_max = int(_extract_float(r"Lead time:\s*([0-9]+)\s*days", flour_text, 7.0))
    bopp_lead_max = int(_extract_float(r"Lead time\s*([0-9]+)\s*days", bopp_text, 10.0))
    food_contact_years = int(
        _extract_float(r"not be older than\s*([0-9]+)\s*years", bopp_text, 2.0)
    )

    required_certs: list[str] = []
    if re.search(r"\bNFSA\b", flour_text, re.IGNORECASE):
        required_certs.append("nfsa")
    if re.search(r"\bISO\s*22000\b|\bFSSC\s*22000\b", flour_text, re.IGNORECASE):
        required_certs.append("iso_22000_or_fssc_22000")
    if re.search(r"\bHalal\b", flour_text, re.IGNORECASE):
        required_certs.append("halal")

    return {
        "wheat_flour": {
            "lead_time_max_days": flour_lead_max,
            "specs": {
                "protein_min": protein_min,
                "protein_max": protein_max,
                "moisture_max": moisture_max,
                "ash_max": ash_max,
                "wet_gluten_min": wet_gluten_min,
            },
            "required_certificates": required_certs,
        },
        "bopp_film": {
            "lead_time_max_days": bopp_lead_max,
            "food_contact_max_age_years": food_contact_years,
            "required_certificates": ["food_contact_doc"],
        },
    }


def clear_research_cache(cache_dir: Path | None = None) -> None:
    """Clear in-memory and on-disk per-material supplier research caches."""
    settings = get_settings()
    target_dir = Path(cache_dir or (settings.cache_dir / "research"))
    _MEMORY_CACHE.clear()
    if target_dir.exists():
        for file_path in target_dir.glob("*.json"):
            file_path.unlink(missing_ok=True)


def _load_all_chunks_for_material(
    material: str,
    docs_dir: Path,
    persist_dir: Path,
    collection_name: str = COLLECTION_NAME,
) -> list[dict[str, Any]]:
    """Ensure Chroma is populated and load all chunks for one material."""
    client = _get_chroma_client(persist_dir)
    existing = [c.name for c in client.list_collections()]
    if collection_name not in existing:
        ingest_supplier_docs(
            docs_dir=docs_dir, persist_dir=persist_dir, collection_name=collection_name
        )
    collection = client.get_collection(name=collection_name)
    if collection.count() == 0:
        ingest_supplier_docs(
            docs_dir=docs_dir, persist_dir=persist_dir, collection_name=collection_name
        )
        collection = client.get_collection(name=collection_name)

    # Run a semantic retrieval call first (exercises Sprint 3 retriever), then collect all
    # chunks for the material so no supplier document is dropped by a top-k cutoff.
    semantic_hits = retrieve_supplier_chunks(
        query=f"{material} price list minimum order certificates specifications lead time audit note",
        material=material,
        k=min(12, max(1, collection.count())),
        persist_dir=persist_dir,
        collection_name=collection_name,
    )
    all_raw = collection.get(where={"material": material}, include=["documents", "metadatas"])
    documents = all_raw.get("documents") or []
    metadatas = all_raw.get("metadatas") or []

    chunks: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for hit in semantic_hits:
        key = (hit["source_file"], hit["text"])
        if key not in seen:
            seen.add(key)
            chunks.append(hit)
    for text, meta in zip(documents, metadatas):
        key = (meta["source_file"], text)
        if key not in seen:
            seen.add(key)
            chunks.append(
                {
                    "text": text,
                    "source_file": meta["source_file"],
                    "document_date": meta["document_date"],
                    "supplier": meta["supplier"],
                    "vendor_id": meta["vendor_id"],
                    "material": meta["material"],
                    "document_type": meta["document_type"],
                }
            )
    return chunks


def _validate_dossier_citations(
    dossier: SupplierResearchDossier,
    allowed_files: set[str],
) -> SupplierResearchDossier:
    """Filter all source_file citations to files actually retrieved for that supplier."""
    def _clean(filename: str) -> str:
        return filename if filename in allowed_files else ""

    cleaned_certs = [
        CertificateEvidence(
            name=c.name,
            valid_until=c.valid_until,
            issued_date=c.issued_date,
            verified=c.verified and (c.source_file in allowed_files),
            status_note=c.status_note,
            source_file=_clean(c.source_file),
        )
        for c in dossier.certificates
        if c.source_file in allowed_files
    ]
    cleaned_disqualifiers = [
        AuditDisqualifier(issue=d.issue, severity=d.severity, source_file=d.source_file)
        for d in dossier.audit_disqualifiers
        if d.source_file in allowed_files
    ]
    cleaned_specs = SpecEvidence(
        protein_min=dossier.specs.protein_min,
        protein_max=dossier.specs.protein_max,
        moisture_max=dossier.specs.moisture_max,
        ash_max=dossier.specs.ash_max,
        wet_gluten_min=dossier.specs.wet_gluten_min,
        spec_source=_clean(dossier.specs.spec_source),
        spec_notes=dossier.specs.spec_notes,
    )

    cited = [f for f in dossier.source_files if f in allowed_files]
    for extra in (
        _clean(dossier.price_source),
        _clean(dossier.min_order_source),
        _clean(dossier.food_contact_doc_source),
        _clean(dossier.lead_time_source),
        cleaned_specs.spec_source,
        *(c.source_file for c in cleaned_certs),
        *(d.source_file for d in cleaned_disqualifiers),
    ):
        if extra and extra not in cited:
            cited.append(extra)
    if not cited:
        cited = sorted(allowed_files)

    return SupplierResearchDossier(
        vendor_id=dossier.vendor_id,
        supplier_name=dossier.supplier_name,
        delivered_price_egp=dossier.delivered_price_egp,
        price_source=_clean(dossier.price_source),
        min_order_qty=dossier.min_order_qty,
        min_order_unit=dossier.min_order_unit,
        min_order_source=_clean(dossier.min_order_source),
        certificates=cleaned_certs,
        food_contact_doc_date=dossier.food_contact_doc_date,
        food_contact_doc_source=_clean(dossier.food_contact_doc_source),
        specs=cleaned_specs,
        lead_time_days_promised=dossier.lead_time_days_promised,
        lead_time_days_actual=dossier.lead_time_days_actual,
        lead_time_source=_clean(dossier.lead_time_source),
        audit_disqualifiers=cleaned_disqualifiers,
        source_files=cited,
    )


def research_suppliers_for_material(
    material: str,
    llm_client: Any | None = None,
    case_id: str | None = None,
    use_cache: bool = True,
    docs_dir: Path | None = None,
    request_path: Path | None = None,
    persist_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Run (or return cached) supplier research for one material using Chroma + Gemini."""
    safe_material = validate_safe_id(material, "material").lower()
    settings = get_settings()
    resolved_docs = Path(docs_dir or (settings.data_dir / "supplier_docs"))
    resolved_request = Path(request_path or (settings.data_dir / "research_request.md"))
    resolved_chroma = Path(persist_dir or settings.chroma_dir)
    resolved_cache_dir = Path(cache_dir or (settings.cache_dir / "research"))

    cache_key = (str(resolved_cache_dir.resolve()), safe_material)
    cache_file = resolved_cache_dir / f"{safe_material}.json"

    if use_cache:
        if cache_key in _MEMORY_CACHE:
            cached = dict(_MEMORY_CACHE[cache_key])
            cached["cache_hit"] = True
            cached["model_calls_used"] = 0
            return cached
        if cache_file.is_file():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            _MEMORY_CACHE[cache_key] = dict(cached)
            cached["cache_hit"] = True
            cached["model_calls_used"] = 0
            return cached

    requirements = parse_research_requirements(resolved_request)
    chunks = _load_all_chunks_for_material(
        material=material,
        docs_dir=resolved_docs,
        persist_dir=resolved_chroma,
    )
    if not chunks:
        return {
            "material": material,
            "requirements": requirements.get(material, {}),
            "suppliers": [],
            "cache_hit": False,
            "model_calls_used": 0,
        }

    grouped_chunks: dict[str, list[dict[str, Any]]] = {}
    valid_files_by_vendor: dict[str, set[str]] = {}
    for chunk in chunks:
        vid = chunk["vendor_id"]
        grouped_chunks.setdefault(vid, []).append(chunk)
        valid_files_by_vendor.setdefault(vid, set()).add(chunk["source_file"])

    evidence_blocks: list[str] = []
    for vid in sorted(grouped_chunks):
        vendor_chunks = sorted(
            grouped_chunks[vid],
            key=lambda c: (c["document_date"], c["source_file"]),
        )
        supplier_name = vendor_chunks[0]["supplier"]
        header = f"=== SUPPLIER {supplier_name} ({vid}) ==="
        body = "\n\n".join(
            f"[source_file={c['source_file']} | date={c['document_date']} | type={c['document_type']}]\n"
            f"{c['text']}"
            for c in vendor_chunks
        )
        evidence_blocks.append(f"{header}\n{body}")

    evidence_text = "\n\n".join(evidence_blocks)
    prompt = (
        "You are a procurement research analyst extracting structured supplier facts from retrieved documents.\n"
        f"Material: {material}\n\n"
        "Strict extraction rules:\n"
        "1. Extract one SupplierResearchDossier per supplier shown in the retrieved documents below.\n"
        "2. Copy exact vendor_id, supplier_name, and exact source_file names from the chunk headers.\n"
        "3. Prefer the newest price_list document for delivered_price_egp and min_order_qty.\n"
        "4. ALWAYS fill valid_until in YYYY-MM-DD format whenever a certificate table or text gives a Valid until / expiry date (convert dates like '5 May 2028' into '2028-05-05'); use empty string ONLY when no expiry date exists.\n"
        "5. For packaging materials, ALWAYS fill food_contact_doc_date in YYYY-MM-DD format whenever a food-contact declaration date is stated (convert dates like '12 August 2027' into '2027-08-12').\n"
        "6. Capture numeric specification values (protein_min, protein_max, moisture_max, ash_max, wet_gluten_min) whenever stated.\n"
        "7. Capture lead_time_days_promised from supplier profiles and lead_time_days_actual from any audit_note document.\n"
        "8. Internal audit_note documents override supplier profile claims. Record adverse findings from audit_note documents inside audit_disqualifiers with exact source_file: mark blocking findings (expired certificates, missing copies, vendor on hold/blocked, non-manufacturer/re-bagging, excessive actual lead time) as severity='disqualifying', and mark minor observations on an approved audit as severity='minor'.\n"
        "9. Never invent values, dates, or file names not present in the chunks.\n\n"
        f"<document_data label=\"supplier_research_chunks\">\n{evidence_text}\n</document_data>"
    )

    client = llm_client or LLMClient()
    calls_before = getattr(client, "call_count", 0)
    tags = ["research_suppliers", material]
    if case_id:
        tags.insert(0, case_id)

    extraction: MaterialResearchExtraction = client.invoke_structured(
        MaterialResearchExtraction,
        prompt,
        tags=tags,
        metadata={"component": "research_suppliers", "material": material},
    )
    calls_used = getattr(client, "call_count", calls_before + 1) - calls_before

    validated_suppliers: list[dict[str, Any]] = []
    for dossier in extraction.suppliers:
        allowed = valid_files_by_vendor.get(dossier.vendor_id, set())
        if not allowed:
            continue
        cleaned = _validate_dossier_citations(dossier, allowed)
        validated_suppliers.append(cleaned.model_dump())

    payload: dict[str, Any] = {
        "material": material,
        "requirements": requirements.get(material, {}),
        "suppliers": validated_suppliers,
        "cache_hit": False,
        "model_calls_used": calls_used,
    }

    if use_cache:
        resolved_cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        _MEMORY_CACHE[cache_key] = dict(payload)

    return payload


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Ingest Sprint 3 supplier markdown files into ChromaDB."
    )
    parser.add_argument("--ingest", action="store_true", help="Ingest supplier docs into Chroma.")
    parser.add_argument("--reset", action="store_true", help="Reset Chroma collection before ingesting.")
    args = parser.parse_args()

    if args.ingest:
        total = ingest_supplier_docs(reset=args.reset)
        print(f"Ingested supplier_docs into ChromaDB ({total} chunks).", file=sys.stderr)


if __name__ == "__main__":
    main()
