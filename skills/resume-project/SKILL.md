---
name: resume-project
description: "Resume an interrupted, blocked, budget-exhausted or approval-waiting DevPipeline run from its persisted checkpoint: validates project identity and source revision, detects external changes, invalidates stale evidence, resets interrupted tasks, records the user's answers/approval and relaunches the workflow without redoing completed work."
argument-hint: "[--dir PATH] [--run RUN_ID] [answers / approval note]"
disable-model-invocation: true
allowed-tools: Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/devpipeline.py *)
---

# /devpipeline:resume-project

User input: $ARGUMENTS

## Steps
1. Project directory = `--dir` or cwd. Check the current state first:
   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/devpipeline.py" status --project "<dir>" [--run <RUN_ID>]`
2. If the phase is `AWAITING_APPROVAL`: show the pending questions or plan (from `stop_reason`, `.devpipeline/requirements.json` `blocking_questions`, or the plan in `.devpipeline/tasks.json`). If the user's input does not already answer/approve them, ask (AskUserQuestion). Compose one approval note, e.g. `Q-1: EUR; Q-2: no SSO; plan approved`.
3. If the phase is `FAILED` and status says `"reopenable": true`, the run failed on a DevPipeline step (e.g. `finish-tasks: invalid base64 JSON payload`), not on the project: tell the user and continue with step 5 — resume reopens it as BLOCKED (`reopened: true`) and keeps the finished work. Otherwise, if the phase is terminal (`COMPLETED`, `CANCELLED`, `FAILED`), do not resume. If it FAILED before development started but planning finished, suggest `/devpipeline:build-project --dir <dir> --reuse-plan` (keeps the validated plan); otherwise suggest a new improve/repair run.
4. For BLOCKED / NEEDS_HUMAN_REVIEW / BUDGET_EXHAUSTED: show `stop_reason` and the remaining follow-ups (non-blocking findings do not need a resume). Resuming only helps if the blocker was resolved (credentials provided, environment fixed, limits raised in `.devpipeline/config.json` `overrides`). Ask the user to confirm the blocker is resolved.
5. **Validate and prepare the resume**:
   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/devpipeline.py" resume --project "<dir>" [--run <RUN_ID>] [--approve-note "<note>"] [--retry-failed] [--overrides-json '<json>']
   ```
   Add `--retry-failed` when tasks are FAILED/BLOCKED and the user wants them attempted again (ask first). Each retried task gets a fresh bounded retry budget, and its previous attempts stay on `devpipeline/<run>/<TASK>-attemptN` branches; the agent is told to reuse that work.
   It checks project identity, detects external changes to the integration worktree, resets interrupted RUNNING tasks to PENDING (tasks whose agent already wrote its result file are listed in `finish_tasks` and recorded by the workflow instead of redone), marks stale reports and returns `workflow_script` + `workflow_args`. If `ok` is false, show `error`/`problems` and stop. Report `external_changes` to the user before continuing.
6. **Relaunch** with the Workflow tool: `scriptPath` = `workflow_script`, `args` = `workflow_args`. Completed steps (analysis, planning, finished tasks) are skipped; stale evidence is re-generated.
7. Report the outcome from the run's final-report.md.

**`workflow_script` is a copy inside the project** (`.devpipeline/runs/<run>/workflow/`), so the Workflow tool can load it whenever the project is inside this session's directories. If it still rejects `scriptPath` ("must be a script path this tool returned, or a file you can already read" — the project is outside the session), copy that file unchanged into the session scratchpad and pass the copy as `scriptPath`, or pass its full contents via the Workflow `script` input. The script is self-contained; `args.plugin_root` still points the helpers at the plugin.

## Notes
- Within the same Claude Code session you can alternatively resume a paused/killed workflow run natively from `/workflows`; the DevPipeline resume above also works across sessions because state lives in `.devpipeline/`.
- Raising limits: edit `.devpipeline/config.json` → `"overrides": {"max_agent_calls": 120}` (validated against `config.schema.json`), or add `--overrides-json '{"max_agent_calls": 120}'` to the resume command. Resume re-reads limits and routing every time and reports them in `config_changes`; if the budget is still spent it refuses with `ok: false` and starts nothing — tell the user which limit to raise. A `warnings` entry about `max_repair_iterations` means the resume can only re-verify. Offer to raise it only when the last repairs were making progress (fewer blocking issues each iteration). If the run stopped for "no progress", "no repairable issue" or "re-verification without code changes" (the warning then says so), **do not offer more iterations**: they repeat the same work at full cost. Recommend instead taking the code from the integration branch (`git merge --no-ff devpipeline/<run>/integration` after review) and handling the remaining findings separately, or fixing the environment/framework cause first.
- A run that stopped with "waiting for your decision" needs the user's answer before resuming: supply what was asked, or waive the criterion with `--overrides-json '{"waived_acceptance_criteria": {"AC-004": "<user's reason>"}}'` (only when the user says so; never waive on your own). `awaiting_user_cleared` lists the issues that are planned again.
- Answers are stored as approvals in the run manifest; the Product Analyst re-runs with them and removes resolved questions.
- Interrupted runs (session closed mid-phase) are first moved to BLOCKED with reason "interrupted", then resumed.
- Evidence produced before an external change is invalidated by fingerprint, never reused.
- Resume never discards task branches; previous attempts' results are kept as `<TASK>.attemptN.json`.
