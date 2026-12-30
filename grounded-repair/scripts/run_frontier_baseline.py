#!/usr/bin/env python3
"""Run independent ephemeral Codex CLI calls with bounded parallelism."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import time
from pathlib import Path


DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "browser_use",
    "computer_use",
    "apps",
    "plugins",
    "multi_agent",
)


def load_jsonl(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def codex_command(
    *,
    model: str,
    reasoning_effort: str,
    sterile_directory: Path,
    output_schema: Path,
    answer_path: Path,
) -> list[str]:
    command = [
        "codex",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-C",
        str(sterile_directory),
        "-c",
        "project_doc_max_bytes=0",
        "-c",
        f'model_reasoning_effort="{reasoning_effort}"',
        "--model",
        model,
        "--output-schema",
        str(output_schema),
        "--json",
        "--output-last-message",
        str(answer_path),
    ]
    for feature in DISABLED_FEATURES:
        command.extend(("--disable", feature))
    command.append("-")
    return command


def run_case(
    item: dict[str, object],
    *,
    experiment_root: Path,
    output_schema: Path,
    model: str,
    reasoning_effort: str,
    timeout_seconds: int,
    max_attempts: int,
    required_string_key: str,
) -> dict[str, object]:
    question_id = str(item["question_id"])
    prompt = Path(str(item["prompt_path"])).read_text()
    sterile_directory = Path(str(item["sterile_directory"]))
    answer_path = experiment_root / "results" / "answers" / f"{question_id}.json"
    status_path = experiment_root / "results" / "status" / f"{question_id}.json"
    raw_directory = experiment_root / "results" / "raw" / question_id
    raw_directory.mkdir(parents=True, exist_ok=True)

    if answer_path.exists() and status_path.exists():
        existing = json.loads(status_path.read_text())
        if existing.get("status") == "completed":
            return existing

    started = time.time()
    final_status: dict[str, object] = {
        "question_id": question_id,
        "status": "failed",
        "attempts": 0,
    }

    for attempt in range(1, max_attempts + 1):
        attempt_answer = raw_directory / f"attempt-{attempt}.answer.json"
        command = codex_command(
            model=model,
            reasoning_effort=reasoning_effort,
            sterile_directory=sterile_directory,
            output_schema=output_schema,
            answer_path=attempt_answer,
        )
        attempt_started = time.time()
        try:
            completed = subprocess.run(
                command,
                input=prompt,
                text=True,
                capture_output=True,
                timeout=timeout_seconds,
                check=False,
            )
            (raw_directory / f"attempt-{attempt}.events.jsonl").write_text(completed.stdout)
            (raw_directory / f"attempt-{attempt}.stderr.txt").write_text(completed.stderr)
            final_status["attempts"] = attempt
            final_status["last_exit_code"] = completed.returncode
            final_status["last_latency_seconds"] = round(time.time() - attempt_started, 3)

            if completed.returncode == 0 and attempt_answer.exists():
                answer = json.loads(attempt_answer.read_text())
                if isinstance(answer, dict) and isinstance(
                    answer.get(required_string_key), str
                ):
                    answer_path.write_text(json.dumps(answer, indent=2) + "\n")
                    final_status.update(
                        {
                            "status": "completed",
                            "latency_seconds": round(time.time() - started, 3),
                            "answer_path": str(answer_path),
                        }
                    )
                    break
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            final_status["attempts"] = attempt
            final_status["last_error"] = f"{type(exc).__name__}: {exc}"

        if attempt < max_attempts:
            time.sleep(5 * (2 ** (attempt - 1)))

    status_path.write_text(json.dumps(final_status, indent=2) + "\n")
    return final_status


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment-root", type=Path, required=True)
    parser.add_argument("--output-schema", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6-astra")
    parser.add_argument("--reasoning-effort", default="medium")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--question-id", action="append")
    parser.add_argument("--timeout-seconds", type=int, default=300)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--required-string-key", default="sql")
    args = parser.parse_args()

    items = load_jsonl(args.experiment_root / "prompt-manifest.jsonl")
    if args.question_id:
        selected = set(args.question_id)
        items = [item for item in items if str(item["question_id"]) in selected]
    if args.limit is not None:
        items = items[: args.limit]

    print(f"Running {len(items)} examples with {args.workers} workers", flush=True)
    results: list[dict[str, object]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {
            executor.submit(
                run_case,
                item,
                experiment_root=args.experiment_root,
                output_schema=args.output_schema,
                model=args.model,
                reasoning_effort=args.reasoning_effort,
                timeout_seconds=args.timeout_seconds,
                max_attempts=args.max_attempts,
                required_string_key=args.required_string_key,
            ): str(item["question_id"])
            for item in items
        }
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            print(
                f"question={result['question_id']} status={result['status']} "
                f"attempts={result['attempts']}",
                flush=True,
            )

    summary = {
        "requested": len(items),
        "completed": sum(item["status"] == "completed" for item in results),
        "failed": sum(item["status"] != "completed" for item in results),
        "workers": args.workers,
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
    }
    summary_path = args.experiment_root / "results" / "latest-run-summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
