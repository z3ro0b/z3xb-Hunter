from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))

import review_audit
import review_runner


class ReviewFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.runs = self.base / "runs"
        self.runs.mkdir()
        self.skills = self.base / "skills"
        self.skills.mkdir()
        self.skill = self.skills / "alpha"
        self.skill.mkdir()
        (self.skill / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: A reusable test skill for validating review behaviour.\nsources: tests\n---\n"
            "# Alpha skill\n\n1. Collect source data and save a structured JSON output.\n",
            encoding="utf-8",
        )
        self.run = self.make_run()
        self.skill_path = self.skill / "SKILL.md"

    def tearDown(self):
        self.temp.cleanup()

    def make_run(self, name="run-a", skill="alpha", checklist="Collect source data", checked=True,
                 output_format="json", output_path="outputs/data.json", output=None):
        run = self.runs / name
        (run / "logs").mkdir(parents=True)
        (run / "outputs").mkdir()
        checkbox = "x" if checked else " "
        (run / "CHECKLIST.md").write_text(f"- [{checkbox}] {checklist}\n", encoding="utf-8")
        (run / "logs" / "collect.log").write_text(
            "STARTED_AT: 2026-12-28T10:00:00Z\n"
            "ACTION: collect source\n"
            "COMMAND: collect --all\n"
            "EXIT_CODE: 0\n"
            "STDOUT:\nrecords=1\n",
            encoding="utf-8",
        )
        if output is None:
            if output_format == "json":
                output = json.dumps({"items": [{"id": "asset-1"}]})
            elif output_format == "csv":
                output = "asset,status\nasset-1,live\n"
            else:
                output = "# Collected source data\n\nOne verified asset.\n"
        (run / output_path).write_text(output, encoding="utf-8")
        schema = {
            "type": "object",
            "required": ["items"],
            "properties": {"items": {"type": "array", "minItems": 1}},
        } if output_format == "json" else None
        manifest = {
            "schema_version": 1,
            "skill": skill,
            "run_id": name,
            "started_at": "2026-12-28T10:00:00Z",
            "completed_at": "2026-12-28T10:10:00Z",
            "producer_model": "producer-model",
            "checklist": "CHECKLIST.md",
            "tasks": [{
                "id": "task-a",
                "description": checklist,
                "mandatory": True,
                "checklist_item": checklist,
                "expected_logs": ["collect-log"],
                "expected_artifacts": ["data-output"],
                "recovery": "Resume this task only; preserve all passing work.",
            }],
            "logs": [{
                "id": "collect-log",
                "path": "logs/collect.log",
                "action": "collect source",
                "command": "collect --all",
                "expected_exit_status": 0,
                "required": True,
            }],
            "artifacts": [{
                "id": "data-output",
                "path": output_path,
                "required": True,
                "format": output_format,
                **({"schema": schema} if schema else {}),
            }],
        }
        (run / "review-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return run

    def reviewer_result(self, status="PASS", evidence=True, description="Collect source data"):
        return {
            "summary": f"Reviewed {description}.",
            "overall_decision": "PASS" if status == "PASS" else "INCOMPLETE",
            "observations": [],
            "assumptions": [],
            "checklist_results": [{
                "task_id": "task-a",
                "description": description,
                "original_checklist_status": "checked",
                "status": status,
                "mandatory": True,
                "evidence": ["logs/collect.log", "outputs/data.json"] if evidence else [],
                "explanation": "Verified captured output and output content.",
                "recovery_instruction": "Complete this task only.",
            }],
            "tool_audit": [],
            "artifact_audit": [],
            "recovery_instructions": [],
        }

    def injected_reviewer(self, value):
        return lambda prompt, model: (value, {"test_reviewer": True, "model": model})

    def test_01_complete_run_passes_and_writes_reports(self):
        result = review_runner.run_review(
            "alpha", str(self.run), skill_path=str(self.skill_path),
            review_model="review-model", reviewer=self.injected_reviewer(self.reviewer_result()),
        )
        self.assertEqual(result["overall_decision"], "PASS")
        self.assertTrue(result["model_independent"])
        review_dir = self.run / "review"
        self.assertTrue((review_dir / "REVIEW-REPORT.md").stat().st_size > 0)
        self.assertTrue((review_dir / "review.json").stat().st_size > 0)
        self.assertFalse((review_dir / "recovery-plan.md").exists())

    def test_02_unchecked_item_without_independent_evidence_is_incomplete(self):
        run = self.make_run(name="unchecked", checked=False)
        result = review_runner.run_review(
            "alpha", str(run), skill_path=str(self.skill_path),
            review_model="review-model",
            reviewer=self.injected_reviewer(self.reviewer_result("PASS", evidence=False)),
        )
        self.assertEqual(result["overall_decision"], "INCOMPLETE")
        self.assertEqual(result["checklist_results"][0]["status"], "INCOMPLETE")

    def test_03_missing_execution_log_is_incomplete(self):
        (self.run / "logs" / "collect.log").unlink()
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["logs"][0]["status"], "INCOMPLETE")
        self.assertEqual(audit["tasks"][0]["status"], "INCOMPLETE")

    def test_04_empty_execution_log_fails(self):
        (self.run / "logs" / "collect.log").write_text("", encoding="utf-8")
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["logs"][0]["status"], "FAIL")
        self.assertEqual(audit["tasks"][0]["status"], "FAIL")

    def test_05_log_with_nonzero_exit_fails(self):
        (self.run / "logs" / "collect.log").write_text(
            "ACTION: collect source\nCOMMAND: collect --all\nEXIT_CODE: 2\nSTDOUT:\nerror\n",
            encoding="utf-8",
        )
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["logs"][0]["status"], "FAIL")

    def test_06_missing_output_artifact_is_incomplete(self):
        (self.run / "outputs" / "data.json").unlink()
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["artifacts"][0]["status"], "INCOMPLETE")
        self.assertEqual(audit["tasks"][0]["status"], "INCOMPLETE")

    def test_07_nonempty_malformed_json_fails(self):
        (self.run / "outputs" / "data.json").write_text("{broken", encoding="utf-8")
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["artifacts"][0]["status"], "FAIL")

    def test_08_placeholder_artifact_is_unverifiable(self):
        (self.run / "outputs" / "data.json").write_text('{"items":["TODO: fill this in"]}', encoding="utf-8")
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["artifacts"][0]["status"], "UNVERIFIABLE")

    def test_09_incorrect_json_schema_fails(self):
        (self.run / "outputs" / "data.json").write_text('{"items":[]}', encoding="utf-8")
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["artifacts"][0]["status"], "FAIL")
        self.assertTrue(audit["artifacts"][0]["schema_errors"])

    def test_10_log_without_captured_output_is_unverifiable(self):
        (self.run / "logs" / "collect.log").write_text(
            "ACTION: collect source\nCOMMAND: collect --all\nEXIT_CODE: 0\n",
            encoding="utf-8",
        )
        audit = review_audit.audit_run(self.run)
        self.assertEqual(audit["logs"][0]["status"], "UNVERIFIABLE")

    def test_11_targeted_recovery_only_mentions_failed_tasks(self):
        (self.run / "logs" / "collect.log").unlink()
        value = self.reviewer_result("INCOMPLETE", evidence=False)
        value["checklist_results"][0]["status"] = "INCOMPLETE"
        result = review_runner.run_review(
            "alpha", str(self.run), skill_path=str(self.skill_path),
            reviewer=self.injected_reviewer(value),
        )
        self.assertIn("task-a", result["recovery_prompt"])
        self.assertIn("Complete this task only", result["recovery_prompt"])
        self.assertTrue((self.run / "review" / "recovery-plan.md").is_file())

    def test_12_successful_recovery_re_review_passes(self):
        (self.run / "logs" / "collect.log").unlink()
        first = self.reviewer_result("INCOMPLETE", evidence=False)
        first["checklist_results"][0]["status"] = "INCOMPLETE"
        failed = review_runner.run_review(
            "alpha", str(self.run), skill_path=str(self.skill_path),
            reviewer=self.injected_reviewer(first),
        )
        self.assertEqual(failed["overall_decision"], "INCOMPLETE")
        (self.run / "logs" / "collect.log").write_text(
            "ACTION: collect source\nCOMMAND: collect --all\nEXIT_CODE: 0\nSTDOUT:\nrecords=1\n",
            encoding="utf-8",
        )
        recovered = review_runner.run_review(
            "alpha", str(self.run), skill_path=str(self.skill_path),
            reviewer=self.injected_reviewer(self.reviewer_result()), attempt=1,
        )
        self.assertEqual(recovered["overall_decision"], "PASS")
        self.assertEqual(recovered["recovery_attempts"], 1)

    def make_fake_claude(self, payload):
        fake = self.base / "claude"
        fake.write_text(
            "#!" + sys.executable + "\n"
            "import json, os\n"
            "print(json.dumps({'result': os.environ['CBH_TEST_REVIEW_RESULT']}))\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        env_payload = json.dumps(payload, ensure_ascii=False)
        return fake, env_payload

    def test_13_manual_review_cli_invocation(self):
        payload = self.reviewer_result()
        fake, encoded = self.make_fake_claude(payload)
        env = os.environ.copy()
        env.update({
            "CBH_CLAUDE_BIN": str(fake),
            "CBH_TEST_REVIEW_RESULT": json.dumps(payload),
            "CBH_REVIEW_MODEL": "review-model",
            "CBH_SKILLS_DIR": str(self.skills),
        })
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "review_runner.py"), "alpha", str(self.run)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue((self.run / "review" / "REVIEW-REPORT.md").is_file())

    def run_stop_hook(self, fake, payload, retries=2, previous_state=None):
        env = os.environ.copy()
        env.update({
            "CBH_REVIEW_AUTO": "1",
            "CBH_REVIEW_MODEL": "review-model",
            "CBH_CLAUDE_BIN": str(fake),
            "CBH_TEST_REVIEW_RESULT": json.dumps(payload),
            "CBH_SKILLS_DIR": str(self.skills),
            "CBH_REVIEW_MAX_RETRIES": str(retries),
        })
        hook_input = {
            "hook_event_name": "Stop",
            "stop_hook_active": bool(previous_state),
            "last_assistant_message": f"Done.\nCBH_REVIEW_RUN={self.run.resolve()}",
        }
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "review_stop_hook.py")],
            input=json.dumps(hook_input), env=env, capture_output=True, text=True, timeout=30,
        )

    def test_14_automatic_stop_hook_integration(self):
        payload = self.reviewer_result()
        fake, _ = self.make_fake_claude(payload)
        proc = self.run_stop_hook(fake, payload)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = json.loads(proc.stdout)
        self.assertNotEqual(output.get("decision"), "block")
        self.assertTrue((self.run / "review" / "review.json").is_file())

    def test_15_retry_limit_emits_critical_failure_and_stops_blocking(self):
        payload = self.reviewer_result("INCOMPLETE", evidence=False)
        fake, _ = self.make_fake_claude(payload)
        first = self.run_stop_hook(fake, payload, retries=1)
        self.assertEqual(json.loads(first.stdout).get("decision"), "block")
        second = self.run_stop_hook(fake, payload, retries=1, previous_state=True)
        outcome = json.loads(second.stdout)
        self.assertNotEqual(outcome.get("decision"), "block")
        state = json.loads((self.run / "review" / "automatic-recovery-state.json").read_text())
        self.assertTrue(state["critical_failure"])
        self.assertEqual(state["retries_used"], 1)

    def test_16_two_skills_with_different_output_formats(self):
        other = self.base / "skills" / "beta"
        other.mkdir()
        (other / "SKILL.md").write_text(
            "---\nname: beta\ndescription: Another independent fixture skill for review validation.\nsources: tests\n---\n"
            "# Beta\nExport data to CSV.\n", encoding="utf-8")
        run = self.make_run(
            name="csv-run", skill="beta", checklist="Export the asset inventory",
            output_format="csv", output_path="exports/assets.csv",
        )
        payload = {
            "summary": "CSV export validated.",
            "overall_decision": "PASS",
            "checklist_results": [{
                "task_id": "task-a", "description": "Export the asset inventory",
                "original_checklist_status": "checked", "status": "PASS", "mandatory": True,
                "evidence": ["logs/collect.log", "exports/assets.csv"],
                "explanation": "CSV contains the declared header and a data row.",
                "recovery_instruction": "",
            }],
        }
        result = review_runner.run_review(
            "beta", str(run), skill_path=str(other / "SKILL.md"),
            reviewer=self.injected_reviewer(payload), review_model="second-reviewer",
        )
        self.assertEqual(result["overall_decision"], "PASS")
        self.assertEqual(result["structural_audit"]["artifacts"][0]["format"], "csv")

    def test_17_output_path_resolves_to_manifest_root(self):
        output = self.run / "outputs" / "data.json"
        self.assertEqual(review_runner.resolve_run(str(output)), self.run.resolve())

    def test_18_wrong_skill_manifest_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "does not match execution manifest"):
            review_runner.run_review(
                "beta", str(self.run), skill_path=str(self.skill_path),
                reviewer=self.injected_reviewer(self.reviewer_result()),
            )

    def test_19_legacy_run_without_manifest_is_never_structural_pass(self):
        legacy = self.runs / "legacy"
        legacy.mkdir()
        (legacy / "TASKS.md").write_text("- [x] Run the legacy export\n", encoding="utf-8")
        audit = review_audit.audit_run(legacy, "alpha")
        self.assertEqual(audit["overall_status"], "UNVERIFIABLE")
        self.assertEqual(audit["checklist_items"][0]["evidence_status"], "CHECKED")

    def test_20_review_skill_cannot_review_itself(self):
        with self.assertRaisesRegex(ValueError, "cannot review itself"):
            review_runner.run_review(
                "review", str(self.run), skill_path=str(self.skill_path),
                reviewer=self.injected_reviewer(self.reviewer_result()),
            )



    def test_21_directory_with_only_empty_files_fails(self):
        directory = self.run / "outputs" / "bundle"
        directory.mkdir()
        (directory / "empty.txt").write_text("", encoding="utf-8")
        audit = {
            "schema_version": 1,
            "skill": "alpha",
            "run_id": "empty-dir",
            "checklist": "CHECKLIST.md",
            "tasks": [{
                "id": "bundle-task", "description": "Create output bundle",
                "mandatory": True, "checklist_item": "Collect source data",
                "expected_artifacts": ["bundle"],
            }],
            "logs": [],
            "artifacts": [{"id": "bundle", "path": "outputs/bundle", "format": "directory"}],
        }
        (self.run / "review-manifest.json").write_text(json.dumps(audit), encoding="utf-8")
        result = review_audit.audit_run(self.run)
        self.assertEqual(result["artifacts"][0]["status"], "FAIL")

    def test_22_blank_jsonl_is_not_meaningful_output(self):
        path = self.run / "outputs" / "data.json"
        path.write_text("\n  \n", encoding="utf-8")
        manifest = json.loads((self.run / "review-manifest.json").read_text())
        manifest["artifacts"][0]["format"] = "jsonl"
        manifest["artifacts"][0].pop("schema", None)
        (self.run / "review-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        result = review_audit.audit_run(self.run)
        self.assertEqual(result["artifacts"][0]["status"], "UNVERIFIABLE")

if __name__ == "__main__":
    unittest.main()
