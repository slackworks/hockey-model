# K8s Workflow Trigger Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the GitHub `schedule:` trigger from the three daily workflows, so the k8s CronJob can trigger them via `workflow_dispatch` instead.

**Architecture:** The workflows already support `workflow_dispatch`. Removing the `schedule:` blocks leaves only the `workflow_dispatch` trigger. The k8s CronJob (in the infra repo) will POST to the workflow_dispatch API endpoint. The stand-aside logic becomes dead code (no schedule events), but the concurrency group still serializes store writes.

**Tech Stack:** GitHub Actions, YAML, Python (tests), pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-k8s-workflow-trigger-design.md`

## Global Constraints

- The k8s manifests live in `git.internal.raccoonfink.com/phaedrus1992/infra` (out of scope for this plan).
- The GitHub token must have "Actions: Read and write" permission, scoped to `slackworks/hockey-model`.
- The CronJobs must fire at the same times as the current GitHub crons:
  - daily-prepare: `14 * * * *` (hourly at :14)
  - daily-report: `44 * * * *` (hourly at :44)
  - daily-report-check: `30 12 * * *` (daily at 12:30)

## Review Focus

- The stand-aside logic (`prepare-stand-aside.sh`) becomes dead code when the `schedule:` trigger is removed. The logic still works, but it never sees a `schedule` event. The concurrency group still serializes store writes, so runs do not collide.
- The `TRIGGER_MINUTE_UTC` constant in `report_trigger.py` is still correct (minute 44), but the docstring says "The scheduler fires..." which is now inaccurate. The k8s CronJob fires, not GitHub's scheduler.

---

### Task 1: Remove the `schedule:` blocks from the three workflows

**Files:**
- Modify: `.github/workflows/daily-prepare.yml:10-11`
- Modify: `.github/workflows/daily-report.yml:17-18`
- Modify: `.github/workflows/daily-report-check.yml:11-12`

**Interfaces:**
- Consumes: Nothing.
- Produces: The three workflows now trigger only via `workflow_dispatch`.

- [ ] **Step 1: Remove the `schedule:` block from `daily-prepare.yml`**

Remove lines 10-11:
```yaml
  schedule:
    - cron: "14 * * * *"
```

The `on:` block should now contain only `workflow_dispatch:`.

- [ ] **Step 2: Remove the `schedule:` block from `daily-report.yml`**

Remove lines 17-18:
```yaml
  schedule:
    - cron: "44 * * * *"
```

The `on:` block should now contain only `workflow_dispatch:`.

- [ ] **Step 3: Remove the `schedule:` block from `daily-report-check.yml`**

Remove lines 11-12:
```yaml
  schedule:
    - cron: "30 12 * * *"
```

The `on:` block should now contain only `workflow_dispatch:`.

- [ ] **Step 4: Verify the workflows still parse**

Run: `python3 -c "import yaml; [yaml.safe_load(open(f)) for f in ['.github/workflows/daily-prepare.yml', '.github/workflows/daily-report.yml', '.github/workflows/daily-report-check.yml']]"`
Expected: No output (success).

---

### Task 2: Update the tests that check the workflow cron

**Files:**
- Modify: `tests/test_daily_report_workflow.py`
- Modify: `tests/test_daily_prepare_workflow.py`

**Interfaces:**
- Consumes: The workflows from Task 1 (no `schedule:` blocks).
- Produces: The tests pass with the new workflow structure.

- [ ] **Step 1: Remove the cron-checking tests from `test_daily_report_workflow.py`**

Remove these tests:
- `test_the_report_runs_every_hour_at_the_trigger_minute` (lines 23-24)
- `test_prepare_runs_every_hour_in_the_gap_between_two_reports` (lines 27-30)

Remove the helper function and regex:
- `_CRON` regex (line 14)
- `_minute` helper function (lines 17-20)

Remove the import:
- `from hockey_model.report_trigger import TRIGGER_MINUTE_UTC` (line 9)

- [ ] **Step 2: Remove the cron-checking test from `test_daily_prepare_workflow.py`**

Remove this test:
- `test_prepare_has_one_hourly_cron` (lines 17-19)

Remove the regex:
- `_CRON` regex (line 14)

Update the docstring (line 1) to remove "its schedule":
```python
"""Tests for the daily-prepare workflow: its cache and its force input."""
```

- [ ] **Step 3: Run the tests to verify they pass**

Run: `uv run pytest tests/test_daily_report_workflow.py tests/test_daily_prepare_workflow.py -v`
Expected: All tests pass.

---

### Task 3: Update the docstring in `report_trigger.py`

**Files:**
- Modify: `src/hockey_model/report_trigger.py:1-14, 21-23`

**Interfaces:**
- Consumes: Nothing.
- Produces: The docstring and comment reflect that the trigger is now a k8s CronJob.

- [ ] **Step 1: Update the docstring**

Change line 3 from:
```python
The scheduler fires at minute ``TRIGGER_MINUTE_UTC`` of every hour. Every trigger that fires
```

To:
```python
The trigger fires at minute ``TRIGGER_MINUTE_UTC`` of every hour. Every trigger that fires
```

- [ ] **Step 2: Update the comment**

Change lines 21-22 from:
```python
# GitHub delays and drops scheduled runs most at the top of the hour, and many workflows also
# use :15, :30, and :45. :44 avoids those times.
```

To:
```python
# Many workflows use :15, :30, and :45. :44 avoids those times.
```

- [ ] **Step 3: Run the tests to verify they pass**

Run: `uv run pytest tests/test_report_trigger.py -v`
Expected: All tests pass.

---

### Task 4: Run the full test suite

**Files:**
- All test files.

**Interfaces:**
- Consumes: The changes from Tasks 1-3.
- Produces: Verification that the changes do not break any tests.

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest`
Expected: All tests pass.

- [ ] **Step 2: Run the linter**

Run: `uv run ruff check .`
Expected: No errors.

- [ ] **Step 3: Run the type checker**

Run: `uv run ty check`
Expected: No errors.

---

### Task 5: Commit the changes

**Files:**
- All modified files.

**Interfaces:**
- Consumes: The changes from Tasks 1-4.
- Produces: A commit with the changes.

- [ ] **Step 1: Stage the changes**

Run: `git add .github/workflows/daily-prepare.yml .github/workflows/daily-report.yml .github/workflows/daily-report-check.yml tests/test_daily_report_workflow.py tests/test_daily_prepare_workflow.py src/hockey_model/report_trigger.py`

- [ ] **Step 2: Commit the changes**

Run: `git commit -m "feat: remove GitHub schedule trigger in favor of k8s CronJob

The k8s CronJob will trigger the workflows via workflow_dispatch instead of
GitHub's schedule. This gives reliable, predictable timing.

Refs #<issue-number>"`

Replace `<issue-number>` with the issue number for this work.

---

## What's left to the builder

- File an issue in the infra repo for the k8s CronJob manifests (the issue body is in the design doc).
- Create the k8s Secret with the GitHub token.
- Create the three k8s CronJobs.
- Test that the CronJobs trigger the workflows correctly.
