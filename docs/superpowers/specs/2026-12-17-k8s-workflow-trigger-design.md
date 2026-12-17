# Design: Move GitHub workflow triggers to k8s CronJob

**Date:** 2026-12-17
**Status:** Draft

## Intent

Move the trigger for the three daily workflows (daily-prepare, daily-report, daily-report-check) from GitHub's `schedule:` cron to a Kubernetes CronJob in the infra repo.

## Why

GitHub's scheduler is unreliable for this repo. It fires 1-3 times per day instead of hourly, despite the cron being set to `14 * * * *` (and similar). This causes missed reports and stale data. A k8s CronJob gives reliable, predictable timing.

## Goals

- Remove the `schedule:` trigger from all three workflows.
- Add k8s CronJobs in the infra repo that trigger the workflows via `workflow_dispatch`.
- Store the GitHub token in a k8s Secret.

## Non-goals

- Changing the workflow logic (the workflows already support `workflow_dispatch`).
- Adding redundancy (the user chose "replace", not "alongside").
- Cleaning up the stand-aside logic (it becomes dead code, but that's a follow-up).

## Constraints

- The k8s manifests live in `git.internal.raccoonfink.com/phaedrus1992/infra`.
- The GitHub token must have "Actions: Read and write" permission, scoped to `slackworks/hockey-model`.
- The CronJobs must fire at the same times as the current GitHub crons:
  - daily-prepare: `14 * * * *` (hourly at :14)
  - daily-report: `44 * * * *` (hourly at :44)
  - daily-report-check: `30 12 * * *` (daily at 12:30)

## Approaches

**Approach 1: Replace the GitHub schedule entirely.**
- Remove the `schedule:` trigger from all three workflows.
- Add k8s CronJobs that trigger the workflows via `workflow_dispatch`.
- The stand-aside logic becomes dead code (no schedule events), but the concurrency group still serializes store writes.
- **Chosen.** The user wants reliable timing, and the stand-aside logic is not needed when there are no scheduled runs.

**Approach 2: Keep the GitHub schedule as a fallback.**
- Keep the `schedule:` trigger in the workflows.
- Add k8s CronJobs that also trigger the workflows.
- The stand-aside logic stays alive, but the interaction between schedule and dispatch runs needs thought.
- **Rejected.** The user wants to replace the GitHub cron, not run alongside it.

## The how

### Hockey-model repo changes

1. Remove the `schedule:` block from `.github/workflows/daily-prepare.yml`.
2. Remove the `schedule:` block from `.github/workflows/daily-report.yml`.
3. Remove the `schedule:` block from `.github/workflows/daily-report-check.yml`.

No other changes. The workflows already support `workflow_dispatch`.

### Infra repo changes

The infra repo needs:
1. A k8s Secret with the GitHub token.
2. Three k8s CronJobs (one per workflow) that POST to the dispatch endpoint.

The CronJobs use a simple image (e.g., `curlimages/curl`) and a script that reads the token from the Secret and POSTs to the API.

The issue body for the infra repo is below.

## Issue body for the infra repo

```markdown
# Add k8s CronJobs to trigger hockey-model workflows

## What

Add three Kubernetes CronJobs that trigger the GitHub workflows in `slackworks/hockey-model` via `workflow_dispatch`.

## Why

The GitHub `schedule:` cron is unreliable for this repo. It fires 1-3 times per day instead of hourly. A k8s CronJob gives reliable, predictable timing.

## What to build

1. A k8s Secret named `hockey-model-github-token` with the GitHub token.
2. Three k8s CronJobs:
   - `hockey-model-daily-prepare`: fires at `14 * * * *`, triggers `daily-prepare.yml`.
   - `hockey-model-daily-report`: fires at `44 * * * *`, triggers `daily-report.yml`.
   - `hockey-model-daily-report-check`: fires at `30 12 * * *`, triggers `daily-report-check.yml`.

## Token permissions

The token must be a fine-grained PAT with:
- Resource owner: the repo's owner (slackworks org or the user's account).
- Repository access: only `slackworks/hockey-model`.
- Permissions: **Actions** → Read and write.

No other permissions are needed. The token only calls the `workflow_dispatch` API endpoint.

## CronJob structure

Each CronJob:
- Uses a simple image (e.g., `curlimages/curl:latest`).
- Reads the token from the Secret.
- POSTs to `https://api.github.com/repos/slackworks/hockey-model/actions/workflows/<workflow-id>/dispatches`.
- Includes the `Accept: application/vnd.github+json` header.
- Includes the `Authorization: Bearer <token>` header.

Example curl command:
```bash
curl -X POST \
  -H "Accept: application/vnd.github+json" \
  -H "Authorization: Bearer $GITHUB_TOKEN" \
  https://api.github.com/repos/slackworks/hockey-model/actions/workflows/daily-prepare.yml/dispatches \
  -d '{"ref":"main"}'
```

## Workflow IDs

The workflow IDs are needed for the API endpoint. They can be found in the GitHub Actions UI or via the API:
- `daily-prepare.yml`
- `daily-report.yml`
- `daily-report-check.yml`

## References

- Design doc: `docs/superpowers/specs/2026-12-17-k8s-workflow-trigger-design.md` in the hockey-model repo.
- GitHub docs: "Create a workflow dispatch event" under REST > Actions > Workflows.
```

## What's left to the builder

- Find the workflow IDs for the three workflows (needed for the API endpoint).
- Decide the exact image and script structure for the CronJobs.
- Create the Secret and CronJob manifests in the infra repo.
- Test that the CronJobs trigger the workflows correctly.
