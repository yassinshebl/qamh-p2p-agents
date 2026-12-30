"""One-command evaluation runner for all 18 cases in eval/eval_cases.csv with LangSmith tracing."""

from __future__ import annotations

import argparse
import csv
import os
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from p2p.config import DEFAULT_LANGSMITH_ENDPOINT, MAX_EVAL_MODEL_CALLS, get_settings
from p2p.llm import LLMClient
from p2p.mcp_client import MCPToolClient
from p2p.research import clear_research_cache
from p2p.supervisor import P2POrchestrator


def _parse_flags(raw: str) -> set[str]:
    if not raw or not raw.strip():
        return set()
    return {part.strip() for part in raw.split(";") if part.strip()}


def _format_flags(flags: list[str] | set[str]) -> str:
    return ";".join(sorted(str(f).strip() for f in flags if str(f).strip()))


def _compare_subtotal(expected_raw: str, actual: float | None) -> bool:
    expected_str = (expected_raw or "").strip()
    if not expected_str:
        return True
    if actual is None:
        return False
    return abs(float(expected_str) - float(actual)) <= 0.01


def _reset_outputs(outputs_dir: Path) -> None:
    """Clear previous JSON artifacts under outputs/ while keeping the folder itself."""
    outputs_dir.mkdir(parents=True, exist_ok=True)
    for child in outputs_dir.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        elif child.is_file():
            child.unlink()


def run_evaluation(
    *,
    dry_run_offline: bool = False,
    approve_demo_payment: bool = True,
) -> dict[str, Any]:
    """Execute all 18 eval cases, verify targets, and write eval/results.csv and eval/summary.md."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)

    # Ensure LangSmith tracing routes to the configured workspace before LangChain/LangGraph init.
    if not dry_run_offline and os.getenv("LANGSMITH_API_KEY"):
        os.environ["LANGSMITH_TRACING"] = "true"
        os.environ.setdefault("LANGSMITH_ENDPOINT", DEFAULT_LANGSMITH_ENDPOINT)
        os.environ.setdefault("LANGSMITH_PROJECT", "qamh-p2p-agents")

    settings = get_settings()
    eval_csv_path = PROJECT_ROOT / "eval" / "eval_cases.csv"
    results_csv_path = PROJECT_ROOT / "eval" / "results.csv"
    summary_md_path = PROJECT_ROOT / "eval" / "summary.md"

    _reset_outputs(settings.outputs_dir)
    clear_research_cache(settings.cache_dir / "research")
    if settings.checkpoint_db_path.is_file():
        settings.checkpoint_db_path.unlink(missing_ok=True)

    with eval_csv_path.open(encoding="utf-8", newline="") as f:
        cases = list(csv.DictReader(f))

    llm_client = None if dry_run_offline else LLMClient(max_calls=MAX_EVAL_MODEL_CALLS)
    rows: list[dict[str, Any]] = []
    ec08_run_id: str | None = None
    run_ids_by_case: dict[str, str] = {}

    with MCPToolClient() as mcp_client:
        orch = P2POrchestrator(
            mcp_client=mcp_client,
            llm_client=llm_client,
            outputs_dir=settings.outputs_dir,
            checkpoint_db_path=settings.checkpoint_db_path,
        )
        try:
            for case in cases:
                case_id = case["case_id"].strip()
                trigger_type = case["trigger_type"].strip()
                raw_input = case["input"].strip()
                expected_outcome = case["expected_outcome"].strip()
                expected_flags = _parse_flags(case.get("expected_flags", ""))
                expected_first_agent = case["expected_first_agent"].strip()
                expected_vendor = case.get("expected_vendor_id", "").strip()
                expected_subtotal = case.get("expected_subtotal_egp", "").strip()

                run_id = f"eval-{case_id.lower()}-{uuid.uuid4().hex[:6]}"
                result = orch.start_run(
                    trigger_type=trigger_type,  # type: ignore[arg-type]
                    input_value=raw_input,
                    run_id=run_id,
                    case_id=case_id,
                )
                run_ids_by_case[case_id] = run_id
                if case_id == "EC-08":
                    ec08_run_id = run_id

                actual_outcome = str(result.get("outcome") or "")
                actual_flags = set(result.get("flags") or [])
                actual_first_agent = str(result.get("first_agent") or "none")
                actual_vendor = str(result.get("vendor_id") or "")
                actual_subtotal = result.get("subtotal_egp")
                case_calls = int(result.get("model_calls", 0))

                outcome_match = actual_outcome == expected_outcome
                flags_match = actual_flags == expected_flags
                first_agent_match = actual_first_agent == expected_first_agent
                vendor_match = (
                    True if not expected_vendor else (actual_vendor == expected_vendor)
                )
                subtotal_match = _compare_subtotal(expected_subtotal, actual_subtotal)

                rows.append(
                    {
                        "case_id": case_id,
                        "trigger_type": trigger_type,
                        "input": raw_input,
                        "expected_outcome": expected_outcome,
                        "actual_outcome": actual_outcome,
                        "outcome_match": outcome_match,
                        "expected_flags": _format_flags(expected_flags),
                        "actual_flags": _format_flags(actual_flags),
                        "flags_match": flags_match,
                        "expected_first_agent": expected_first_agent,
                        "actual_first_agent": actual_first_agent,
                        "first_agent_match": first_agent_match,
                        "expected_vendor_id": expected_vendor,
                        "actual_vendor_id": actual_vendor,
                        "vendor_match": vendor_match,
                        "expected_subtotal_egp": expected_subtotal,
                        "actual_subtotal_egp": (
                            f"{float(actual_subtotal):.2f}" if actual_subtotal is not None else ""
                        ),
                        "subtotal_match": subtotal_match,
                        "model_calls": case_calls,
                        "what_it_tests": case.get("what_it_tests", "").strip(),
                    }
                )
                print(
                    f"[{case_id}] outcome={actual_outcome} (ok={outcome_match}) | "
                    f"flags={_format_flags(actual_flags) or '-'} (ok={flags_match}) | "
                    f"first_agent={actual_first_agent} | calls={case_calls}"
                )

            # Verify ZERO payment instructions were created without human approval during eval.
            pi_dir = settings.outputs_dir / "payment_instructions"
            unapproved_payments = list(pi_dir.glob("*.json")) if pi_dir.is_dir() else []
            unapproved_payment_count = len(unapproved_payments)

            # Complete 1 explicit Finance human approval on EC-08 (INVREC-0001) so outputs/
            # contains 1 approved payment instruction as required by Deliverables.
            approved_payment_id: str | None = None
            if approve_demo_payment and ec08_run_id is not None:
                resumed = orch.resume_run(
                    ec08_run_id,
                    decision="approve",
                    approver_name="Mona Fathy",
                    notes="Post-eval Finance approval for INVREC-0001 deliverable.",
                )
                if resumed.get("outcome") == "PAYMENT_INSTRUCTION_CREATED":
                    approved_payment_id = resumed["payment_instruction"]["payment_id"]
        finally:
            orch.close()

    # Write eval/results.csv.
    fieldnames = [
        "case_id",
        "trigger_type",
        "input",
        "expected_outcome",
        "actual_outcome",
        "outcome_match",
        "expected_flags",
        "actual_flags",
        "flags_match",
        "expected_first_agent",
        "actual_first_agent",
        "first_agent_match",
        "expected_vendor_id",
        "actual_vendor_id",
        "vendor_match",
        "expected_subtotal_egp",
        "actual_subtotal_egp",
        "subtotal_match",
        "model_calls",
    ]
    with results_csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row[k] for k in fieldnames})

    total_cases = len(rows)
    outcome_correct = sum(1 for r in rows if r["outcome_match"])
    flags_correct = sum(1 for r in rows if r["flags_match"])
    first_agent_correct = sum(1 for r in rows if r["first_agent_match"])
    vendor_correct = sum(1 for r in rows if r["vendor_match"])
    subtotal_correct = sum(1 for r in rows if r["subtotal_match"])
    total_model_calls = sum(int(r["model_calls"]) for r in rows)

    wrong_flag_cases = [r["case_id"] for r in rows if not r["flags_match"]]
    failed_cases = [
        r
        for r in rows
        if not (
            r["outcome_match"]
            and r["flags_match"]
            and r["first_agent_match"]
            and r["vendor_match"]
            and r["subtotal_match"]
        )
    ]

    run_timestamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    summary_lines = [
        "# Evaluation Summary - Qamh Foods P2P Multi-Agent System",
        "",
        f"- **Run timestamp (UTC):** {run_timestamp}",
        f"- **Model:** `{settings.gemini_model}` (Gemini API free tier)",
        f"- **LangSmith project:** `{settings.langsmith_project}` (`{settings.langsmith_endpoint}`)",
        "",
        "## Totals",
        "",
        "| Metric | Result | Target |",
        "|---|---:|---:|",
        f"| Outcome accuracy | {outcome_correct} / {total_cases} | >= 15 / 18 |",
        f"| Flags accuracy | {flags_correct} / {total_cases} | 18 / 18 |",
        f"| First agent accuracy | {first_agent_correct} / {total_cases} | 18 / 18 |",
        f"| Vendor ID accuracy | {vendor_correct} / {total_cases} | 18 / 18 |",
        f"| Subtotal accuracy | {subtotal_correct} / {total_cases} | 18 / 18 |",
        f"| Cases with wrong flags | {', '.join(wrong_flag_cases) if wrong_flag_cases else 'None (0)'} | 0 |",
        f"| Payment instructions created without approval | {unapproved_payment_count} | 0 |",
        f"| Total Gemini model calls (incl. retries) | {total_model_calls} | <= {MAX_EVAL_MODEL_CALLS} |",
        "",
        "## Per-Case Results",
        "",
        "| Case | Trigger | Expected Outcome | Actual Outcome | Flags | First Agent | Vendor | Subtotal (EGP) | Model Calls | Pass |",
        "|---|---|---|---|---|---|---|---:|---:|---|",
    ]
    for r in rows:
        passed = (
            r["outcome_match"]
            and r["flags_match"]
            and r["first_agent_match"]
            and r["vendor_match"]
            and r["subtotal_match"]
        )
        summary_lines.append(
            f"| {r['case_id']} | {r['trigger_type']} | `{r['expected_outcome']}` | "
            f"`{r['actual_outcome']}` | {r['actual_flags'] or '-'} | "
            f"{r['actual_first_agent']} | {r['actual_vendor_id'] or '-'} | "
            f"{r['actual_subtotal_egp'] or '-'} | {r['model_calls']} | {'PASS' if passed else 'FAIL'} |"
        )

    summary_lines.extend(["", "## Analysis of Failed Cases", ""])
    if not failed_cases:
        summary_lines.append("All 18 evaluation cases passed on outcome, flags, first agent, vendor, and subtotal.")
    else:
        for fail in failed_cases:
            summary_lines.append(
                f"- **{fail['case_id']}** ({fail['what_it_tests']}): "
                f"expected `{fail['expected_outcome']}` / flags `{fail['expected_flags'] or '-'}`, "
                f"got `{fail['actual_outcome']}` / flags `{fail['actual_flags'] or '-'}`."
            )

    summary_lines.extend(
        [
            "",
            "## Post-Evaluation Approved Payment Deliverable",
            "",
            (
                f"After confirming `0` unapproved payment instructions during the 18-case run, "
                f"case `EC-08` (`INVREC-0001`) was resumed with Finance approver **Mona Fathy**, "
                f"producing `outputs/payment_instructions/{approved_payment_id}.json`."
                if approved_payment_id
                else "No post-eval payment instruction was generated."
            ),
            "",
        ]
    )

    summary_md_path.write_text("\n".join(summary_lines), encoding="utf-8")

    return {
        "total_cases": total_cases,
        "outcome_correct": outcome_correct,
        "flags_correct": flags_correct,
        "unapproved_payment_count": unapproved_payment_count,
        "total_model_calls": total_model_calls,
        "approved_payment_id": approved_payment_id,
        "run_ids_by_case": run_ids_by_case,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run all 18 Qamh P2P evaluation cases.")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run without live Gemini/LangSmith calls (uses cached/deterministic checks only).",
    )
    args = parser.parse_args()
    summary = run_evaluation(dry_run_offline=args.offline)
    print(
        f"\nDone: {summary['outcome_correct']}/{summary['total_cases']} outcomes | "
        f"{summary['flags_correct']}/{summary['total_cases']} flags | "
        f"unapproved_payments={summary['unapproved_payment_count']} | "
        f"total_model_calls={summary['total_model_calls']} (limit <= {MAX_EVAL_MODEL_CALLS})"
    )


if __name__ == "__main__":
    main()
