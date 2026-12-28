---
name: review
description: "Independently review a completed skill execution: checklist, logs, artifacts, evidence, and targeted recovery. Usage: /review <skill-name> <run-id-or-output-path> [--recover]"
---

# /review

Invoke the standalone review skill for the exact completed execution.

## Usage

- /review <skill-name> <run-directory>
- /review <skill-name> <artifact-path>
- /review <skill-name> <run-id> (only when CBH_RUNS_DIR maps it unambiguously)
- Add --recover to request the bounded targeted-recovery flow.

Resolve the exact run first. Read the target skill instructions and its original checklist; inspect logs and artifact contents. Never select a different run because it looks newer. Prefer scripts/review_runner.py for a separate reviewer model. Write reports inside the selected run's review/ directory.

Do not accept the producer's final message, checkbox state, or a non-empty file as proof by itself. Do not modify original evidence. Never review the Review skill recursively.
