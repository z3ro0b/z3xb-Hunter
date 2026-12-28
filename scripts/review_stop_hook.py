#!/usr/bin/env python3
"""Optional Stop hook. Only reviews explicit absolute CBH_REVIEW_RUN markers."""
from __future__ import annotations
import json, os, re, subprocess, sys
from pathlib import Path

MARKER = re.compile(r"(?m)^CBH_REVIEW_RUN=(.+?)\s*$")

def emit(value):
    sys.stdout.write(json.dumps(value, ensure_ascii=False) + "\n")

def main():
    if os.environ.get("CBH_REVIEW_AUTO", "").lower() not in {"1", "true", "yes", "on"}:
        return 0
    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        return 0
    message = hook_input.get("last_assistant_message", "")
    match = MARKER.search(message if isinstance(message, str) else "")
    if not match:
        return 0
    run_value = match.group(1).strip().strip("\"'")
    run_dir = Path(run_value).expanduser()
    if not run_dir.is_absolute() or not run_dir.is_dir():
        emit({"systemMessage": f"Auto Review skipped: CBH_REVIEW_RUN must be an existing absolute run directory: {run_value}"})
        return 0

    plugin_root = Path(__file__).resolve().parent.parent
    runner = plugin_root / "scripts" / "review_runner.py"
    review_dir = run_dir / "review"
    state_path = review_dir / "automatic-recovery-state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    except (OSError, ValueError):
        state = {}
    attempts = int(state.get("retries_used", 0))
    max_retries = max(0, min(5, int(os.environ.get("CBH_REVIEW_MAX_RETRIES", "2"))))
    skill_name = state.get("skill")
    if not skill_name:
        manifest = run_dir / "review-manifest.json"
        if manifest.is_file():
            try:
                skill_name = json.loads(manifest.read_text(encoding="utf-8")).get("skill")
            except (OSError, ValueError):
                pass
    if str(skill_name or "").lower() == "review":
        return 0

    cmd = [sys.executable, str(runner), str(skill_name or "unknown"), str(run_dir),
           "--attempt", str(attempts), "--recover"]
    if os.environ.get("CBH_REVIEW_MODEL"):
        cmd += ["--model", os.environ["CBH_REVIEW_MODEL"]]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=int(os.environ.get("CBH_REVIEW_HOOK_TIMEOUT", "900")),
                              check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        emit({"systemMessage": f"Automatic Review could not run: {exc}. Use /review manually."})
        return 0
    if proc.returncode == 2:
        emit({"systemMessage": f"Automatic Review could not resolve this run. {proc.stderr[-1200:]} Use /review manually."})
        return 0
    review_json = review_dir / "review.json"
    try:
        report = json.loads(review_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        emit({"systemMessage": "Automatic Review did not produce review.json. Completion remains unverified; run /review manually."})
        return 0
    decision = report.get("overall_decision", "INCOMPLETE")
    skill_name = report.get("skill", skill_name or "unknown")
    retry_state = {
        "skill": skill_name, "run_dir": str(run_dir), "retries_used": attempts,
        "max_retries": max_retries, "last_decision": decision, "reviewed_at": report.get("reviewed_at"),
    }
    if decision in {"PASS", "PASS WITH WARNINGS"}:
        retry_state["recovery_outcome"] = "accepted"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(retry_state, indent=2), encoding="utf-8")
        emit({"systemMessage": f"Review completed: {decision}. Report: {review_dir / 'REVIEW-REPORT.md'}"})
        return 0
    if attempts >= max_retries:
        retry_state["recovery_outcome"] = "retry limit reached; unresolved mandatory requirements remain"
        retry_state["critical_failure"] = True
        state_path.write_text(json.dumps(retry_state, indent=2), encoding="utf-8")
        emit({"systemMessage": f"CRITICAL REVIEW FAILURE: {decision}. Retry limit ({max_retries}) reached. Unresolved work remains. See REVIEW-REPORT.md and recovery-plan.md."})
        return 0
    retry_state["retries_used"] = attempts + 1
    retry_state["recovery_outcome"] = "targeted recovery requested"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(retry_state, indent=2), encoding="utf-8")
    prompt = report.get("recovery_prompt") or (
        f"Review failed for {skill_name}. Read {review_dir / 'recovery-plan.md'} and complete only failed sections. "
        "Preserve passing work and append genuine logs. Then finish with "
        f"CBH_REVIEW_RUN={run_dir}"
    )
    # stop_hook_active may be true here: retries_used/max_retries is the loop guard.
    emit({"decision": "block", "reason": prompt[:9000]})
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
