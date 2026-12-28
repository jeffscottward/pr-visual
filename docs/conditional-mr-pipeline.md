# Start a GitLab MR pipeline only when it is needed

## Overview

`pr-visual` puts a before-vs-after graphic at the top of a GitHub pull request (PR) or a GitLab merge request (MR). For an MR, the method `GitLab.set_body` in the `pr-visual` script writes the new description. Before this change it then always requested a new MR pipeline (a CI run that belongs to the MR).

It requested that pipeline for one CI job: `pr-visual-check`, which a repo gets with an `include:` (see the README). The job fails when the first 15 lines of the description have no graphic. A check that ran before the graphic was added stays red until the job runs again.

Now `pr-visual` requests the pipeline only when the newest MR pipeline has a `pr-visual-check` job.

## Problem

Some repos do not include the job. The usual sequence there was:

1. An agent pushed a commit or opened the MR. GitLab started MR pipeline A.
2. The agent ran `pr-visual`. The script updated the description and started MR pipeline B on the same commit.

Pipeline B checked nothing new and repeated the full test run, which can take many minutes.

## Goals

- When the newest MR pipeline has a `pr-visual-check` job, `pr-visual` requests one new MR pipeline, as before.
- When the newest MR pipeline has no such job, `pr-visual` requests none.
- When the MR has no MR pipeline yet, `pr-visual` requests none. A pipeline that starts later reads the updated description, so a request now would only add a duplicate.

## Non-goals

- No change to the graphic, the MR description text or the GitHub path.
- No change to the `pr-visual-check` job. A repo that has it sees a difference only when the MR has no MR pipeline yet, the newest one lacks the job (for example a skipped pipeline), or the API read fails: then no pipeline is requested.
- No search in child pipelines, and no match on other job names. The `include:` setup puts a job with the exact name `pr-visual-check` in the MR pipeline itself.

## Proposed behavior

The script updates the description, lists the pipelines of the MR, reads the jobs of the newest MR pipeline, and then requests a new pipeline or returns. Each message starts with `pr-visual: `.

| Newest MR pipeline | Action | Message |
|---|---|---|
| Has a `pr-visual-check` job | Request a new MR pipeline | stdout: `started MR pipeline <new id> so pr-visual-check sees the graphic` |
| Same, but the request fails | None | stderr: `could not start a new MR pipeline (<error>); start one by hand` |
| Has no such job | None | stdout: `no pr-visual-check job in MR pipeline <newest id>; no new pipeline started` |
| Does not exist | None | stdout: `no MR pipeline yet; the next one sees the graphic` |
| Cannot be read (API error) | None | stderr: `could not read the MR pipelines (<error>); if this repo has a pr-visual-check job, start an MR pipeline by hand` |

A failed read or request never changes the exit code, because the description update already succeeded.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Always request a pipeline, as before | It repeats a full test run in each repo without the job. |
| Read `.gitlab-ci.yml` | The script would have to resolve `include:` and `rules:` itself. The jobs of a real pipeline already show the result. |
| A setting per repo, or a command-line flag | Each repo or each caller must set it and keep it correct. |
| Use `head_pipeline` from the `PUT` response | One request fewer, but it is a stored value that can lag after a push. |
| Retry only the `pr-visual-check` job, in repos that have it | A live test on 2026-12-28 showed that a retried job sees the new description, so this would also remove the full extra run in those repos. It needs rules for running, passed and skipped jobs, and this change is limited to repos without the job. It is a candidate for a separate change, which can reuse the job list that the script now reads. |

## Risks

- **The API read fails in a repo with the job.** A red check then blocks the later stages of the old pipeline until someone starts a new one. The warning gives that instruction.
- **GitLab is still creating the first MR pipeline.** It is then not in the list, and the script requests none. GitLab builds the variables of a job when a runner takes it (GitLab source, not measured here), so a check that starts after the update sees the graphic.
- **No pipeline follows.** An MR without an MR pipeline, or with a skipped one, for example after a push that skips CI, gets no check result until something starts one.
- **An extra pipeline can still start in a repo with the job.** This happens when the check already passed, or when it has not run yet. It was so before this change.
- **Access and load.** The script uses the same token as before. It adds one request for the pipeline list and one per 100 jobs, each with the existing 60-second limit.

## Detailed Implementation Plan

### Files

| File | Action | Change |
|---|---|---|
| `pr-visual` | Modify | `GitLab.set_body` calls the new method `_refresh_check`, which uses the new method `_newest_mr_pipeline`; the old comment above the request goes, because it said that a pipeline keeps the description from its creation, and the live test showed otherwise |
| `tests/test_gitlab_pipeline.py` | New | Tests against a fake GitLab HTTP server, Python standard library only |
| `.github/workflows/tests.yml` | New | Run the tests on each PR and each push to `main`; no existing workflow runs tests |
| `README.md` | Modify | After the "GitLab check" line: "GitLab: a run starts a new MR pipeline only when the newest MR pipeline has a `pr-visual-check` job; else it starts none." |
| `docs/conditional-mr-pipeline.md` | New | This document |

### Script

1. `GitLab.set_body` keeps the description `PUT` first. An error of the `PUT` still ends the run.
2. `_newest_mr_pipeline` lists the pipelines of the MR and takes the newest one with the source `merge_request_event`; the list also has push pipelines. GitLab lists MR pipelines first, newest first, so one page of 100 is enough.
3. It reads the jobs of that pipeline, page by page, from the project that the pipeline belongs to. For a fork MR that can be the fork.
4. `_refresh_check` acts on the result as in the table above. The `POST`, its message and its exception handler are the existing ones.

### Tests

The fake server covers these groups: job present and absent, no MR pipeline, push and fork pipelines, list order, paging, and API errors of each request. The cases check the number of `POST` requests and the message. Against the old script, the cases that expect no request after a successful description update fail.

### Rollout and rollback

After the merge, update each installed copy of the script. Verify on real MRs. In a repo without the job, the number of MR pipelines stays the same and the "no job" message appears. In a repo with the job, exactly one new MR pipeline starts and its check passes. To roll back, revert the commit and update the copies again.
