# Incident log

Every real-world failure of DevPipeline itself (not of the projects it builds): what was observed,
the root cause, how it was diagnosed, the fix, and the regression test that keeps it fixed.
Add a new entry for every new field problem **before** fixing it, and keep entries short.

Diagnostics to collect first (all local, nothing uploaded):

| Question | Where to look |
|---|---|
| What happened, in order? | `.devpipeline/runs/<run>/events.jsonl` (filter out `AGENT_STARTED/STOPPED`) |
| Why did a task fail? | `runs/<run>/tasks.json` → `failure_reason`; `agent-results/<TASK>.json` (+ `.attemptN.json`) |
| Why did a gate fail? | latest `runs/<run>/gates/gate-NNN.json` → `failing_mandatory`, per-gate `reason`; `issues/ISSUE-*.json` |
| Did a relay corrupt or lose a helper result? | `runs/<run>/ops/relay-failure-*.json` (true output vs relayed, field diff) |
| What did a helper really print? | `runs/<run>/ops/<invocation>-<seq>-<command>.json` (op cache) |
| How long did checks take, which one hung? | `runs/<run>/test-reports/checks-*.json` (`duration_ms`), `logs/<label>--<check>.log`, `ops/jobs/<job>.log` |
| Which DevPipeline version ran? | `runs/<run>/manifest.json` → `framework_version`; protocol errors in events |

Useful one-liner (events without agent noise):
```bash
python3 -c "import json,sys;[print(e['ts'][11:19],e['event'],e.get('task_id',''),(e.get('detail') or '')[:120]) for e in map(json.loads,open(sys.argv[1])) if e['event'] not in ('AGENT_STARTED','AGENT_STOPPED','CHECKPOINT_CREATED')]" .devpipeline/runs/<run>/events.jsonl
```

---

## INC-001 — Relay mis-copied a long, repetitive task list (0.1.1 → 0.1.2)
- **Observed:** BIST bot run ended `FAILED` after `finish-tasks` "failed integrity check" 3×; `TASK_COMPLETED` logged 3 times for one task.
- **Root cause:** the Haiku relay rewrote `$.tasks[8].agent` (`technical-writer` → `backend-engineer`) in a 9-entry list where 8 entries were `backend-engineer` — the same mistake on every retry. Retries also re-executed the (state-changing) helper.
- **Diagnosis:** recomputed checksums from the workflow journal; diffed raw helper stdout vs relayed object.
- **Fix:** op keys make helpers idempotent (retry returns the recorded result); `finish-tasks`/`verify-merge` relay only deltas (`updates`); third attempt uses another model; raw UTF-8 output; 3 failures → `BLOCKED` (resumable) + `ops/relay-failure-*.json`.
- **Tests:** integration 21, 22; unit `test_op_key_makes_operations_idempotent`.
- **Lesson:** never relay data the workflow already has; assume an LLM relay repeats patterns.

## INC-002 — Agent results rejected for harmless shape mistakes (0.1.2 → 0.1.5)
- **Observed:** correct work discarded: missing `run_id`/`agent`/`issues`, extra `evidence`, artifacts as strings, `evidence_path: null`, free-text `issues`.
- **Root cause:** strict schema validation of agent-written files with no coordinator-side normalisation.
- **Fix:** `normalize_result()` fills identity fields the coordinator knows, converts artifacts/issues, drops nulls; identity conflicts and missing status/summary still fail. Task prompts include the exact JSON skeleton.
- **Tests:** integration 23; unit `test_result_normalisation_keeps_real_errors`, `test_normalisation_null_evidence_and_string_issues`.

## INC-003 — `undefined is not an object (evaluating 'tasks.filter')` (0.1.3)
- **Observed:** istanbul-reels run crashed after planning, all 16 tasks PENDING.
- **Root cause:** version skew. The plugin is read **from its source folder**; the helpers were updated while a workflow started with the old engine was running, and the new `finish-tasks` output (deltas) lacked the `tasks` list the old engine expected.
- **Fix:** protocol handshake (`PROTOCOL` in `devpipeline.py` = `PROTOCOL` in `engine.js`, sent on every call; mismatch → `BLOCKED`, nothing changed); legacy engines still get full lists; `prepare --reuse-plan` to keep a validated plan after a framework failure.
- **Tests:** integration 24; unit `test_protocol_handshake`.
- **Rule:** do not edit the DevPipeline folder while runs are active; bump `PROTOCOL` whenever the helper↔workflow JSON contract changes.

## INC-004 — Hook guard blocked `finalize`; run stuck without report (0.1.4)
- **Observed:** run ended BLOCKED, no `final-report.md`, phase left in `DEVELOPING`; relay-failure showed `true_output: {}` and the relayed text "pipeline-operator may only run a single DevPipeline helper script".
- **Root cause:** the stop reason (with orchestrator advice `… | recovery advice: …`) is passed single-quoted; the guard's metacharacter check ignored quoting and saw `|`.
- **Fix:** quote-aware scan (`_outside_single_quotes`, handles `'\''`); real unquoted operators still denied.
- **Tests:** unit `test_operator_quoted_metacharacters_are_literal`.
- **Lesson:** an empty `true_output` in relay-failure means the helper never ran — look at hooks/permissions, not at the relay.

## INC-005 — TASK-013 discarded 3× (lost hours of work) (0.1.4)
- **Observed:** review-screen task FAILED: no result → schema errors → `ownership violation: ['AGENTS.md']` after a 4 h attempt; every retry reset the branch.
- **Root cause:** (a) INC-002 gaps; (b) any out-of-ownership edit failed the whole task; (c) `worktree add -B` overwrote previous attempts.
- **Fix:** out-of-ownership edits are reverted and reported (`OWNERSHIP_REVERTED`); previous attempts preserved on `<TASK>-attemptN` branches and offered to the next attempt; `resume --retry-failed` for a user-approved fresh retry budget.
- **Tests:** integration 25, 26.

## INC-006 — Check run exceeded the relay's 600 s Bash limit (0.1.5)
- **Observed:** resumed run BLOCKED in `TESTING`; relay-failure said run-checks "was moved to background … output never captured".
- **Root cause:** all checks run in one helper call (here 445–572 s, then > 600 s); half of them ran twice because architect-declared checks duplicated discovered ones under other names.
- **Fix:** detached check jobs (`start-checks` + `wait-checks` in ≤ 9 min slices, `max_check_wait_minutes`); dedupe by command + cwd.
- **Tests:** unit `test_long_checks_run_as_detached_job_with_bounded_waits`, `test_declared_check_dedupes_identical_discovered_check`; real-runtime smoke "detached check job survived its starting relay".
- **Rule:** no helper invoked through the relay may run longer than ~9 minutes; long work must be a job.

## INC-007 — Secret scan / dependency audit produced unfixable findings (0.1.5)
- **Observed:** `secret_scan` failed with 76 findings; repair tasks returned PARTIAL; `dependency-audit` failed on dev-only `prisma` advisories.
- **Root cause:** the name=value heuristic flagged test fixtures, code identifiers (`tokenHash = sha256(…)`), placeholder values, cache-key names, and matched across line breaks (`TOKEN=` + next line); audits included dev dependencies.
- **Fix:** heuristic limited to literal values (unquoted only in env/config files), skipped in test/mock/fixture paths, no cross-line matching, identifier-like names and placeholder words ignored; strong key formats still everywhere. Audits use `--omit=dev` / `--prod`.
- **Tests:** unit `test_secret_scan_precision`.
- **Lesson:** a gate the agents cannot satisfy without weakening tests is a framework bug — check precision on the real project before blaming agents.

## INC-008 — `scriptPath` rejected when the plugin is outside the session (fixed 0.1.6)
- **Observed:** "scriptPath must be a script path this tool returned, or a file you can already read" (macOS and Windows).
- **Root cause:** the Workflow tool only loads scripts from the session's working/added directories; the plugin folder is elsewhere.
- **Fix:** `prepare`/`resume` copy the workflow to `.devpipeline/runs/<run>/workflow/` (inside the project) and return that path. Fallback (project outside the session): copy to the scratchpad or pass via `script`.
- **Tests:** unit `test_prepare_reads_request_from_stdin_dash_and_copies_workflow`.

## INC-009 … INC-016 — bist-bot on Windows could not reach COMPLETED (0.1.5 → 0.1.6)
Run `run-20261127-221735-176ccc` (Windows, Git Bash, miniconda, profile fast). One field report, eight framework bugs:

| # | Observed | Root cause | Fix | Test |
|---|---|---|---|---|
| 009 | resumed run BUDGET_EXHAUSTED after 10 s; manifest `max_agent_calls: 40`, config.json `80` | limits copied into the manifest at prepare; resume never re-read config.json | `refresh_config` on resume (+ `--overrides-json`), refuse when still exhausted, runtime counted from `resumed_at` | `test_resume_rereads_limits_from_config_json`, `…keeps_prepare_time_cli_overrides` |
| 010 | secret-scan ERROR "shell metacharacters" | generated command embedded the Windows plugin path (`\`) and was validated like a user command | built-in, argv with `sys.executable` | `test_secret_scan_is_builtin_…` |
| 011 | `pip-audit` (no args) → 224 vulns in conda/torch | discovered audit had no scope; declared `-r requirements.txt` ran in addition | scoped commands; declared same-tool check supersedes; gate counts declared audits | `test_pip_audit_is_scoped_…` |
| 012 | integration/e2e/accessibility NOT_RUN in every repair | for Python only architecture.json could declare them, owned by nobody in repair | `[tool.devpipeline.checks]`, `tests/<kind>/` discovery, actionable issue text, repair owns the named files | `test_python_project_can_declare_checks…`, `test_missing_check_issue_says_how…` |
| 013 | `contract_change_requests[0]: missing 'contract'/'change'; unexpected 'title'` → PARTIAL → FAILED, fix lost | shape never given to agents; CCRs had no consumer; PARTIAL repairs discarded | shape in prompt/contract, normalisation, CCR → architect issue/contract task, partial repairs merged | `test_contract_change_request_*`, integration 27 |
| 014 | "missing agent result" ×4, a retry each | result file not written / written relative to the worktree | salvage from worktree or from the returned status+summary (protocol 3) | `test_missing_result_is_salvaged`, integration 28 |
| 015 | "claims PASS with exit code 2" for correct error-path tests | no way to express an expected non-zero exit | `expected_exit_code`; unexplained → ERROR entry, task kept | `test_expected_nonzero_exit_…` |
| 016 | `code_qa FAIL: "code_qa report PASS"`; bandit "PASS without log evidence" with logs present; Playwright MCP "Connection closed" | failing checks added no note; relative `log_path` resolved against the helper's cwd; `.mcp.json` ran `npx` (a .cmd on Windows) | notes per failing check; evidence resolved vs run dir/worktree/project + `/c/…`; node launcher `scripts/mcp_npx.mjs` | `test_report_gate_reason_…`, `test_relative_log_path_…`, `test_mcp_server_is_started_through_node…` |

Also found while diagnosing (same Windows root): `/dev/stdin` request file (`--request-file -` now); `os.kill(pid, 0)` in `wait-checks` **terminates** a process on Windows (`pid_alive` uses OpenProcess/GetExitCodeProcess); detached job flags; the hook guard's read-only-reviewer check compared a backslash path with `.devpipeline/runs/` and denied reviewers their verdict files; `%TEMP%` scratch root; `python3` missing on PATH.
- **Lesson:** a repair loop is only as good as the paths a repair agent may touch. For every mandatory gate, ask "which file would fix this, and does any repair task own it?". And run the Windows checklist (paths with `\`, `.cmd` shims, `os.kill`, `/dev/*`, `str(Path)` comparisons) on every new helper.

## INC-017 — istanbul-reels: generated files and mislabelled evidence would have blocked completion (0.1.7)
- **Observed (reviewing the BLOCKED run before resuming):** `next-env.d.ts` committed by "QA tests" and changed again by the post checks; ISSUE-002/018 "qa step modified files outside its allowed paths" (`next-env.d.ts`, `AGENTS.md`); `ai_evaluation` NOT_RUN although 5 deterministic evals passed (`evidence_type: mock`); `security_review` FAIL on a dev-only prisma advisory; `task_completion` FAIL on two failed repair tasks.
- **Root cause:** Next.js rewrites `next-env.d.ts` on every build/dev (different content each) → the check fingerprint is taken before the build, so evidence was stale after every run, and the QA commit flagged the file. The ai-evaluation skill told agents to label fake-model results `mock`, which the gate rejects. The security skill prescribed a full `npm audit` / bare `pip-audit`. A FAILED repair stayed "incomplete" forever unless re-planned.
- **Diagnosis:** `git show --stat` of the QA commit, `git status` of the integration worktree, gate re-evaluated with the new code on a copy of `.devpipeline` (never on the live run).
- **Fix:** restore check side effects (`_restore_side_effects`); revert out-of-scope QA/docs edits; executed (exit 0 + log) checks count; moot failed repairs don't block; skill texts corrected.
- **Tests:** unit `IstanbulReelsResumeTests` (4).
- **Earlier hang (same run, 0.1.3):** checks ran in one relay call; at 600 s the relay retried and started a *second* concurrent check run (logs restart at 14:44), whose e2e suite competed for port 3100 → INC-006, fixed in 0.1.5 by idempotent detached jobs.
- **Lesson:** preview the gate on a copy of the run with the current code before every resume; check that every mandatory gate failure has an owner who can fix it.

## INC-022 — Şehri Seyret: a mis-copied relay payload ended the run FAILED (0.2.2)
- **Observed:** run `run-20261202-115931-df10dc` (macOS, 0.2.1, build) ended FAILED in DEVELOPING after 8/16 tasks: `finish-tasks: invalid base64 JSON payload: … number of data characters (2313) cannot be 1 more than a multiple of 4`. The agents for TASK-009/011/012 had finished and written their result files. Their changes (4, 11 and 2 files) were left uncommitted in their worktrees. The report suggested `/devpipeline:resume-project`, but FAILED is terminal, so resume would have refused.
- **Root cause:** the workflow passes data to the helpers as base64 inside the command, and the relay (Haiku) retypes that command into Bash. The relay output checksum (INC-001) only protects the output, not the command, so one dropped character went unnoticed until decoding. `mustOp` then mapped the helper error to terminal FAILED, and on resume `resume_check` reset RUNNING tasks to PENDING, which would have thrown the finished work away.
- **Diagnosis:** events.jsonl (`RUN_BLOCKED … FAILED`), ops/ (no op 19 cached, so the helper never ran), the task worktrees (`git status`), agent-results/ (all three present). Resume was previewed on a scratch copy of `.devpipeline` with the fix: it reopened the run and listed `finish_tasks` = TASK-009/011/012.
- **Fix:** checksummed payloads with an `input_corrupt` relay retry (protocol 5); helper step failures stop BLOCKED; a shorter summary payload; resume finishes RUNNING tasks that have a result file and a worktree; resume reopens FAILED runs whose reason is a DevPipeline step error; a copying rule in the operator agent.
- **Tests:** unit `test_field_0_2_2` (5), integration 33–35.
- **Lesson:** anything an LLM relay copies needs an integrity check on both sides, the command as well as the output. A step inside DevPipeline that fails must never cost the user the project's work.

## INC-021 — bist-bot: a transient git failure ended the run FAILED (0.2.1)
- **Observed:** run `run-20261127-221735-176ccc` (Windows, 0.1.7) ended FAILED in TESTING: `wait-checks: check job crashed: git add -A -- . :(exclude,glob)**/*.md :(exclude,glob)docs/** failed: ` (empty stderr, job log 0 bytes). The check report had already been written with a valid fingerprint 8 s earlier.
- **Root cause:** the second `tree_fingerprint` call in `op_run_checks` (`sm.fingerprints`) failed once, right after the e2e check (exit 4, playwright missing). It could not be reproduced: a clean tree, no paths over 260 chars, the same call from a detached process exits 0 with the same tree id. A file still held by a test process is the most likely cause. Two framework faults turned that into a lost run: no retry, and `mustOp('wait-checks')` mapped any job crash to terminal FAILED.
- **Diagnosis:** read-only, via a remote session: events.jsonl, ops/jobs/*.result.json, the job log, and a temporary-index replay of the exact pathspec in the root and the integration worktree.
- **Fix:** fingerprint retried 3× with a fresh index; a crashed check job stops BLOCKED (resumable, and resume uses a new job id); git errors carry the exit code.
- **Tests:** unit `FingerprintRetryTests` (2), integration 32.
- **Lesson:** an environmental failure in a deterministic step must stop resumable, never FAILED. FAILED is for a run that cannot go on.

## INC-020 — istanbul-reels: the repair loop never converged (0.2.0)
- **Observed:** after 0.1.9 the run still ended NEEDS_HUMAN_REVIEW with all 9 repair iterations used (16 over two resumes, about 3 days). The only failing mandatory gate was code_qa: its "e2e (playwright)" entry was NOT_RUN, left to browser QA, and the runner's e2e had passed. The user then finished the project with one prompt ("fix the bugs and deploy").
- **Root cause (design, not one bug):** (1) every reviewer/QA finding marked blocking blocked, whatever its severity: the favicon 404 (low), medium a11y/flaky-test/build notes, each filed 2 or 3 times by different agents. (2) A QA report's NOT_RUN entry failed its gate even when the runner had proven that kind on the same revision. (3) With no repairable issue the loop kept re-verifying while the failing gate set changed: gates 9 to 12 flipped between browser_qa and code_qa with no code change.
- **Diagnosis:** read-only. Per gate, the blocking issue ids with severity and source agent (gates/gate-*.json plus issues/), and the failing_mandatory sequence. A replay of quality_gate.evaluate on a scratch copy with the new rules gave passed=True.
- **Fix:** `blocking_min_severity` (agent findings below it are follow-ups; deterministic ones are never demoted); a review or QA verdict resting only on follow-ups passes; NOT_RUN/SKIPPED QA entries covered by a passing runner check of the same kind; at most one re-verify-only iteration; default `max_repair_iterations` 3; prompt rule against duplicate issues; targeted re-verification (each repair round used to re-run all 5 QA agents, browser QA and performance included, whatever was repaired); a resume warning against more iterations after a no-progress stop.
- **Tests:** unit `test_field_0_2_0` (12), integration 31 and the updated 2+3, and the `test_field_0_1_8` architect fixture is now severity high.
- **Lesson:** a quality gate that never says "good enough" costs more than the defects it catches. Every rule should be able to answer: would the user stop the release for this? If not, it is a follow-up.

## INC-019 — istanbul-reels: parallel QA agents took each other's ports (0.1.9)
- **Observed:** NEEDS_HUMAN_REVIEW after 7 repair iterations. 20 of 23 gates passed, and no blocking issues were open. The two mandatory failures were browser_qa (full e2e exit 1: one ENOENT on a Playwright trace file; MCP pass NOT_RUN, "port 3000 busy") and code_qa (e2e NOT_RUN, "port 3100 held by next dev pid 69022"). The agents said the process was "not started by QA".
- **Root cause:** `qaFanout` ran up to `max_parallel_agents` QA agents together in one worktree. Code QA ran the e2e suite and the render suite while browser QA started the app and ran the same e2e suite. They shared ports and `test-results/`. pid 69022 was almost certainly the other QA agent's server.
- **Diagnosis:** read-only. events.jsonl showed `code-qa-engineer` and `browser-qa-engineer` starting in the same second in every verification. test-reports/checks-repair-7-post.json had every check at exit 0, e2e included (the runner runs alone). The browser_qa summary also blamed "a concurrent vitest render run".
- **Fix:** `qaWaves` puts at most one app-starting QA agent (code QA, browser QA, performance) in each wave and fills the waves with the others. Retries use the same waves. The prompt tells these agents to stop what they start and never to report a busy port as a result.
- **Tests:** integration 30 (fails with the old scheduling).
- **Lesson:** agents that share a worktree also share ports, output folders and caches. When two agents disagree with the deterministic runner on the same fingerprint, look for overlap in events.jsonl before blaming the code.

## INC-018 — istanbul-reels: one user decision blocked every repair for two iterations (0.1.8)
- **Observed:** NEEDS_HUMAN_REVIEW after 5 repair iterations with the same blockers: the sandbox probe false negative (ISSUE-040/051/052), the accepted CC-R3-001 change never implemented (ISSUE-041/042), and AC-004 live evaluation (ISSUE-043). In tasks.json, TASK-941/942-R4 and TASK-951/952-R5 were "dependency failed", and TASK-940-R4 and TASK-950-R5 were NEEDS_INPUT. browser_qa was ERROR, "AC-0xx e2e journey covered by suite: PASS without exit code 0".
- **Root cause:** `op_plan_repair` made every repair task depend on the iteration's architect task, and `blocked_by_failure` blocks dependents of a BLOCKED task. ISSUE-043 needs only a user decision, but it was routed to the architect every iteration, so that decision blocked every repair. The browser QA report listed one PASS entry per AC with the suite's `log_path` but without `exit_code`. The engine also stopped a resume when a *contract* task was BLOCKED; repair tasks were already exempt.
- **Diagnosis:** read-only: tasks.json (dependencies and failure reasons), agent-results/TASK-950-R5.json, issues/ISSUE-04x.json, and the check order in test-reports/checks-repair-5-post.json. The sandbox test passed 5/5 in this session, both alone and right after the render suite (`docker image inspect` took 0.02 s). The probe failure is intermittent, and it is project code (`src/server/render/status.ts`, an immediate single retry).
- **Fix:** an `after` ordering for repairs (they never inherit the architect's failure); `park_for_user` on NEEDS_INPUT, skipped by planning and cleared on resume; `waived_acceptance_criteria`; shared suite exit code for per-AC entries; contract tasks exempt like repairs; "stalled" counts only iterations in which a repair actually ran (the preview had dropped ISSUE-040/041/042 as stalled although they were never tried); a resume warning when the repair budget is spent.
- **Tests:** unit `test_field_0_1_8` (6), the updated no-progress test in `test_state_gate`, integration 29.
- **Lesson:** an issue that needs the user must never sit on the dependency path of issues an agent can fix. Ask of every NEEDS_INPUT: "what else waits on this task?"

## Earlier hardening (independent review before first field use)
Gate evidence provenance (only coordinator-recorded check reports; QA reports only from the owning agent), unparseable test counts = NOT_RUN, typed approvals, repair-resume, superseded repair tasks, AI evaluation forced by an active ai-engineer, user-checkout change detection, temp-path hook exemption order. See CHANGELOG 0.1.0 "Hardened after independent verification".
