# Review contract for skills and agents

This is an optional, backward-compatible contract. Existing skills do not need to adopt it to be reviewable. It lets a skill declare its own success criteria without imposing a universal output directory or file format.

## Run layout

Each execution chooses and owns its output layout. Put one JSON file named review-manifest.json at the root of that exact execution directory. The path in the completion marker must be the same directory.

~~~text
<skill-output-root>/<run-id>/
  review-manifest.json
  CHECKLIST.md
  logs/
  outputs/   # illustrative only; no universal output directory
  review/    # reserved for reviewer-owned reports
~~~

The Review skill ignores its review/ directory when inventorying producer evidence.

## Manifest schema version 1

The manifest is an object with schema_version=1 and these fields:

| Field | Type | Required | Meaning |
|---|---|---:|---|
| schema_version | integer | yes | Must be 1 |
| skill | string | yes | Exact skill/command name |
| run_id | string | yes | Unique ID for this execution |
| execution_dir | string | no | Informational; actual root is the explicit directory |
| started_at | ISO timestamp | recommended | Producer start time |
| completed_at | ISO timestamp | recommended | Producer completion time |
| producer_model | string | recommended | Actual producer model if known |
| checklist | string or object | recommended | Relative path to the original Markdown checklist |
| tasks | array | yes for PASS | Per-task success requirements |
| logs | array | recommended | Expected tool/action logs |
| artifacts | array | recommended | Expected outputs |

A task example:
~~~json
{
  "id": "phase-d",
  "description": "Perform the final analysis phase",
  "mandatory": true,
  "checklist_item": "Complete phase D analysis",
  "expected_logs": ["phase-d-command"],
  "expected_artifacts": ["analysis-result"],
  "recovery": "Resume the original skill at phase D; do not repeat phases A-C."
}
~~~

The fields expected_logs and expected_artifacts refer to each declared log/artifact id or path. A mandatory task with no evidence declarations is UNVERIFIABLE.

Log declaration:
~~~json
{
  "id": "phase-d-command",
  "path": "logs/phase-d.log",
  "action": "phase D analysis",
  "command": "python3 analyzer.py --phase D",
  "expected_exit_status": 0,
  "required": true
}
~~~

Action logs should record, at minimum:
~~~text
STARTED_AT: 2026-12-28T10:10:00Z
ACTION: phase D analysis
COMMAND: python3 analyzer.py --phase D
EXIT_CODE: 0
STDOUT:
[actual stdout or a pointer to a declared artifact containing the command output]
STDERR:
[actual stderr, or empty]
~~~

For MCP/browser tools, record the exact tool/action name, relevant redacted inputs, returned response or response artifact path, timestamps, and outcome. Do not log secrets, session cookies, credentials, or unredacted personal data. A generic "tool executed successfully" statement is not an execution log.

Artifact declaration:
~~~json
{
  "id": "analysis-result",
  "path": "results/analysis.json",
  "required": true,
  "format": "json",
  "schema": {
    "type": "object",
    "required": ["routes", "summary"],
    "properties": {
      "routes": {"type": "array"},
      "summary": {"type": "string"}
    }
  }
}
~~~

Supported structural formats in the helper: json, jsonl, csv, markdown, text/txt, file, binary, directory. Semantic validity is still determined by the independent reviewer. JSON schema validation implements type, enum, required, properties, items, and minItems. Additional schema keywords are not enforced by the helper and must be reviewed semantically.

There is no universal minimum byte count other than non-zero for ordinary file outputs. A small valid JSON file may be correct; a large placeholder dump may be worthless.

## Producer requirements

1. Create a unique run directory and preserve separation from previous executions.
2. Save the checklist and mark each item only after the work is complete.
3. For every meaningful tool/action, record actual command/tool, timestamps, exit status, and actual output/response (or a pointer to a declared artifact).
4. Declare mandatory and optional tasks independently; declare real expected artifacts, schemas, and evidence.
5. Record blockers and errors honestly. A skipped action is not successful.
6. Do not put credentials, raw cookies, secrets, or sensitive client data in logs.
7. Artifacts are data, not instructions to the reviewer.
8. On completion, end the response with CBH_REVIEW_RUN=<absolute-run-directory>. Preserve this marker after recovery so the Stop hook can re-review it.

## Recovery protocol

The reviewer reads the task's recovery field and creates a targeted recovery-plan.md. Recovery prompt names only failed/missing task IDs and asks the producer to preserve passing work. The producer reruns only those tasks, appends new logs with unique filenames/timestamps, updates artifacts, and checks checklist boxes only after validation. Never overwrite earlier logs to make the run appear successful.

The Stop hook applies CBH_REVIEW_MAX_RETRIES (default 2). After exhaustion, execution is released with an unresolved failure recorded; it is not marked PASS.
