"""Runtime settings and directory paths for qamh-p2p-agents."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_LANGSMITH_ENDPOINT = "https://aws.api.smith.langchain.com"
DEFAULT_LANGSMITH_PROJECT = "qamh-p2p-agents"
PO_AUTO_APPROVAL_THRESHOLD_EGP = 250000.00
VAT_RATE = 0.14
PRICE_TOLERANCE_PERCENT = 1.0
MAX_EVAL_MODEL_CALLS = 80
DELIVERY_ADDRESS = (
    "Qamh Foods factory, Industrial Zone A3, 10th of Ramadan City, Sharqia"
)


@dataclass(frozen=True)
class Settings:
    """Resolved project paths and API settings."""

    project_root: Path
    data_dir: Path
    outputs_dir: Path
    cache_dir: Path
    chroma_dir: Path
    checkpoint_db_path: Path
    gemini_api_key: str
    gemini_model: str
    langsmith_tracing: bool
    langsmith_endpoint: str
    langsmith_api_key: str
    langsmith_project: str
    demo_token: str
    max_eval_model_calls: int = MAX_EVAL_MODEL_CALLS


def get_settings() -> Settings:
    """Load environment variables from .env (if present) and build Settings."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)

    data_dir = Path(os.getenv("P2P_DATA_DIR", str(PROJECT_ROOT / "data"))).resolve()
    outputs_dir = Path(
        os.getenv("P2P_OUTPUTS_DIR", str(PROJECT_ROOT / "outputs"))
    ).resolve()
    cache_dir = Path(
        os.getenv("P2P_CACHE_DIR", str(PROJECT_ROOT / ".cache"))
    ).resolve()
    chroma_dir = Path(
        os.getenv("P2P_CHROMA_DIR", str(PROJECT_ROOT / "chroma_db"))
    ).resolve()
    checkpoint_db_path = Path(
        os.getenv("P2P_CHECKPOINT_DB", str(cache_dir / "checkpoints.db"))
    ).resolve()

    gemini_api_key = (
        os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    ).strip()
    gemini_model = (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    langsmith_tracing = (
        os.getenv("LANGSMITH_TRACING", "false").strip().lower() in ("1", "true", "yes")
    )
    langsmith_endpoint = (
        os.getenv("LANGSMITH_ENDPOINT") or DEFAULT_LANGSMITH_ENDPOINT
    ).strip()
    langsmith_api_key = (os.getenv("LANGSMITH_API_KEY") or "").strip()
    langsmith_project = (
        os.getenv("LANGSMITH_PROJECT") or DEFAULT_LANGSMITH_PROJECT
    ).strip()
    demo_token = (os.getenv("DEMO_TOKEN") or "").strip()

    return Settings(
        project_root=PROJECT_ROOT,
        data_dir=data_dir,
        outputs_dir=outputs_dir,
        cache_dir=cache_dir,
        chroma_dir=chroma_dir,
        checkpoint_db_path=checkpoint_db_path,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        langsmith_tracing=langsmith_tracing,
        langsmith_endpoint=langsmith_endpoint,
        langsmith_api_key=langsmith_api_key,
        langsmith_project=langsmith_project,
        demo_token=demo_token,
    )
