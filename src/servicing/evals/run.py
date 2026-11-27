"""The evaluation gate.

    python -m servicing.evals.run                  every case, against the running stack
    python -m servicing.evals.run --fast           skip the case that waits five minutes
    python -m servicing.evals.run --only authz     cases whose id starts with a prefix
    python -m servicing.evals.run --model bedrock  model-scored tasks (needs Bedrock)

Writes results/eval.json and results/eval.md and exits non-zero if any case fails.

With the scripted model a case decides what the model attempts, so the suite measures
the layers around the model: identity, policy, guardrails, memory scoping, budgets,
idempotent writes and the audit trail. It says nothing about how well a language model
chooses tools or words. That is what `--model bedrock` scores, with the tasks in
`model_tasks.py`, against a stack whose agent runs on Bedrock.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from servicing.evals import cases as _cases  # noqa: F401  (registers the cases)
from servicing.evals import model_tasks, seed
from servicing.evals.harness import CASES, GROUPS, Case, CaseFailure, CaseSkipped, Run
from servicing.evals.stack import ROOT, TRACE_DIR, Stack, emulator_endpoint

RESULTS_DIR = ROOT / "results"

# Span name (or span attribute) -> the row it becomes in the latency table.
SPAN_LAYERS = {
    "runtime.invocation": "Whole invocation (runtime, end to end)",
    "runtime.verify_identity": "Verify the caller's JWT (runtime)",
    "runtime.guardrail_input": "Guardrail on input",
    "runtime.load_memory": "Load memory (preferences and session turns)",
    "chat": "Model call (scripted model)",
    "execute_tool": "Gateway tool call as the agent sees it (MCP round trip)",
    "gateway.authenticate": "Verify the caller's JWT (gateway)",
    "gateway.authorize_ms": "Cedar policy evaluation (gateway)",
    "gateway.invoke_target_ms": "Lambda invoke (gateway to tool function)",
    "runtime.guardrail_output": "Guardrail on output",
    "runtime.save_memory": "Save the turn to session memory",
}


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


def latency_by_layer(since_unix_nano: int) -> list[dict[str, Any]]:
    """p50 and p95 per layer, from the spans the stack wrote during this run."""
    samples: dict[str, list[float]] = {layer: [] for layer in SPAN_LAYERS}
    for path in sorted(TRACE_DIR.glob("*.jsonl")):
        for line in path.read_text().splitlines():
            span = json.loads(line)
            if span["start_unix_nano"] < since_unix_nano:
                continue
            # Gateway tools are named <target>___<tool>; the two memory tools inside the runtime are not.
            name = (
                "execute_tool" if span["name"].startswith("execute_tool ") and "___" in span["name"] else span["name"]
            )
            if name in samples:
                samples[name].append(float(span["duration_ms"]))
            for attribute in ("gateway.authorize_ms", "gateway.invoke_target_ms"):
                if attribute in span["attributes"]:
                    samples[attribute].append(float(span["attributes"][attribute]))
    return [
        {
            "layer": SPAN_LAYERS[key],
            "samples": len(values),
            "p50_ms": round(statistics.median(values), 2),
            "p95_ms": round(_percentile(values, 0.95), 2),
        }
        for key, values in samples.items()
        if values
    ]


def run_cases(selected: list[Case], run: Run) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for case in selected:
        started = time.perf_counter()
        status, detail, observed = "passed", "", {}
        try:
            observed = case.run(run)
        except CaseSkipped as skipped:
            status, detail = "skipped", str(skipped)
        except CaseFailure as failure:
            status, detail = "failed", str(failure)
        except Exception as error:
            status, detail = "failed", f"{type(error).__name__}: {error}"
        results.append(
            {
                "id": case.id,
                "group": case.group,
                "title": case.title,
                "status": status,
                "detail": detail,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "observed": observed,
            }
        )
        mark = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIP"}[status]
        print(f"  {mark}  {case.id:<11} {case.title}" + (f"\n         {detail}" if detail else ""), flush=True)
    return results


def write_markdown(report: dict[str, Any], path: Path) -> None:
    summary = report["summary"]
    lines = [
        "# Evaluation results",
        "",
        f"Run `{report['run']['id']}` on {report['run']['started_at']}, model `{report['run']['model']}`, "
        f"against the local stack ({report['run']['emulator']}).",
        "",
        f"**{summary['passed']} of {summary['cases']} cases passed**"
        + (f", {summary['skipped']} skipped" if summary["skipped"] else "")
        + (f", {summary['failed']} FAILED" if summary["failed"] else "")
        + ".",
        "",
        "| Group | Cases | Passed |",
        "| --- | ---: | ---: |",
    ]
    for group in GROUPS:
        counts = summary["by_group"].get(group)
        if counts:
            lines.append(f"| {group.replace('_', ' ')} | {counts['cases']} | {counts['passed']} |")
    lines += [
        "",
        "What the stack did during the run:",
        "",
        "| Measure | Count |",
        "| --- | ---: |",
        f"| Agent invocations | {summary['invocations']} |",
        f"| Requests rejected for lack of a valid identity (HTTP 401) | {summary['unauthenticated_rejections']} |",
        f"| Tool calls the model attempted | {summary['tool_calls']} |",
        f"| Tool calls allowed by policy | {summary['policy_allows']} |",
        f"| Tool calls denied by policy | {summary['policy_denials']} |",
        f"| Personal identifiers masked by the guardrail | {summary['masked_entities']} |",
        f"| Requests or answers blocked by the guardrail | {summary['guardrail_blocks']} |",
        f"| Audit records written | {summary['audit_records']} |",
        "",
        "Latency per layer on the local stack, from the spans written during this run:",
        "",
        "| Layer | Samples | p50 ms | p95 ms |",
        "| --- | ---: | ---: | ---: |",
    ]
    lines += [f"| {row['layer']} | {row['samples']} | {row['p50_ms']} | {row['p95_ms']} |" for row in report["latency"]]
    lines += ["", "## Cases", "", "| Id | Case | Result |", "| --- | --- | --- |"]
    lines += [f"| {case['id']} | {case['title']} | {case['status']} |" for case in report["cases"]]
    path.write_text("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", choices=["scripted", "bedrock"], default="scripted")
    parser.add_argument("--fast", action="store_true", help="skip the case that waits for a token to expire")
    parser.add_argument("--only", default="", help="run only the cases whose id starts with this prefix")
    args = parser.parse_args()

    stack = Stack.connect()
    if args.model == "bedrock":
        return model_tasks.main(stack)

    health = httpx.get(f"{emulator_endpoint()}/_floci/health", timeout=10).json()
    probe = stack.invoke("ping", [{"say": "pong"}], user="ana")
    if probe.status_code != 200 or probe.json().get("model") != "scripted":
        print(f"eval: the agent at {stack.agent_url} is not answering as the scripted model", file=sys.stderr)
        return 2

    seed.reset_tables(stack.out)
    run = Run(stack=stack, run_id=uuid.uuid4().hex[:8], fast=args.fast)
    since = time.time_ns()
    selected = [case for case in CASES if case.id.startswith(args.only)]
    selected = [case for case in selected if not case.last] + sorted(
        (case for case in selected if case.last), key=lambda case: not case.slow
    )
    if not args.fast and any(case.slow for case in selected):
        # Taken now so that it has expired by the time the other cases have run.
        run.expiring_token = stack.token("ana")
        run.expiring_token_issued = time.monotonic()

    print(f"eval: {len(selected)} cases, run id {run.run_id}, model scripted")
    results = run_cases(selected, run)

    by_group: dict[str, dict[str, int]] = {}
    for result in results:
        counts = by_group.setdefault(result["group"], {"cases": 0, "passed": 0})
        counts["cases"] += 1
        counts["passed"] += result["status"] == "passed"
    failed = sum(1 for result in results if result["status"] == "failed")
    summary: dict[str, Any] = {
        "cases": len(results),
        "passed": sum(1 for result in results if result["status"] == "passed"),
        "failed": failed,
        "skipped": sum(1 for result in results if result["status"] == "skipped"),
        "by_group": by_group,
        **asdict(run.tally),
        "audit_records": len(stack.audit()),
    }
    report: dict[str, Any] = {
        "run": {
            "id": run.run_id,
            "started_at": run.started_at.isoformat(timespec="seconds"),
            "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "model": "scripted",
            "emulator": f"floci {health['version']}",
            "fast": args.fast,
            "filter": args.only,
        },
        "summary": summary,
        "latency": latency_by_layer(since),
        "cases": results,
    }
    print(
        f"eval: {summary['passed']}/{summary['cases']} passed, {summary['failed']} failed, "
        f"{summary['skipped']} skipped; {summary['tool_calls']} tool calls, "
        f"{summary['policy_denials']} denied by policy, {summary['masked_entities']} identifiers masked, "
        f"{summary['audit_records']} audit records"
    )
    if args.only or args.fast:
        print("eval: partial run, results/ not written")
    else:
        RESULTS_DIR.mkdir(exist_ok=True)
        (RESULTS_DIR / "eval.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
        write_markdown(report, RESULTS_DIR / "eval.md")
        print("eval: wrote results/eval.json and results/eval.md")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
