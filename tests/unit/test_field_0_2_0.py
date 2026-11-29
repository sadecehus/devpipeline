"""Convergence rules from the istanbul-reels post-mortem (0.2.0, INC-020): follow-ups never loop the repair."""
import unittest

from helpers import write

import devpipeline as dp
import state_manager as sm
from dpcore.util import read_json

from test_state_gate import GateFixture


def review_issue(iid, severity, source="final-reviewer"):
    return {"id": iid, "source_agent": source, "title": f"{severity} finding", "description": "d", "severity": severity,
            "category": "visual", "assigned_agent": "backend-engineer", "blocking": True, "status": "OPEN",
            "requirement_ids": ["REQ-001"], "acceptance_criteria": [], "affected_files": []}


def blocking_titles(f):
    docs = [read_json(x) for x in sorted((f.rd / "issues").glob("ISSUE-*.json"))]
    return {d["title"]: d["blocking"] for d in docs if d.get("source_agent") != "pipeline-operator"}


def reject_with(f, *issues):
    rv = read_json(f.rd / "reviews/final_review.json")
    rv.update({"approved": False, "status": "REPAIR_REQUIRED", "blocking_issues": list(issues)})
    write(f.rd / "reviews/final_review.json", rv)


class SeverityFloorTests(unittest.TestCase):
    def test_low_and_medium_review_findings_are_follow_ups(self):
        f = GateFixture()
        f.checks(); f.qa(); f.final()
        reject_with(f, review_issue("ISSUE-083", "low"), review_issue("ISSUE-084", "medium"))
        res, g = f.gate()
        self.assertEqual(g["final_review"]["status"], "PASS", g["final_review"]["reason"])
        self.assertIn("follow-ups", g["final_review"]["reason"])
        self.assertTrue(res["passed"], {k: v["reason"] for k, v in g.items() if v["mandatory"] and v["status"] != "PASS"})
        self.assertEqual(blocking_titles(f), {"low finding": False, "medium finding": False}, "follow-ups stay visible, not blocking")

    def test_high_findings_still_block(self):
        f = GateFixture()
        f.checks(); f.qa(); f.final()
        reject_with(f, review_issue("ISSUE-090", "high"))
        res, g = f.gate()
        self.assertEqual(g["final_review"]["status"], "FAIL")
        self.assertEqual(blocking_titles(f), {"high finding": True})

    def test_strict_profile_blocks_on_medium(self):
        f = GateFixture(profile="strict")
        f.checks(); f.qa(); f.final()
        reject_with(f, review_issue("ISSUE-084", "medium"), review_issue("ISSUE-083", "low"))
        res, g = f.gate()
        self.assertEqual(g["final_review"]["status"], "FAIL")
        self.assertEqual(blocking_titles(f), {"medium finding": True, "low finding": False})

    def test_deterministic_failures_are_never_demoted(self):
        f = GateFixture("test('bad', () => assert.strictEqual(1, 2))\n")
        with sm.mutate(f.project, f.run) as m:
            m["config"]["blocking_min_severity"] = "critical"
        f.checks(); f.qa(); f.final()
        res, g = f.gate()
        self.assertEqual(g["unit_tests"]["status"], "FAIL")
        self.assertTrue(res["blocking_issue_ids"], "a failing test blocks whatever the floor")


class QaReportTests(unittest.TestCase):
    def report(self, f, entry_status, status="PASS", issues=()):
        log = write(f.rd / "logs/qa.log", "ok")
        write(f.rd / "test-reports/code_qa.json", {
            "run_id": f.run, "agent": "code-qa-engineer", "kind": "code_qa", "source_fingerprint": f.fps()["prod"], "status": status,
            "summary": "s", "issues": list(issues), "checks": [
                {"name": "lint", "kind": "code_qa", "status": "PASS", "evidence_type": "executed", "exit_code": 0, "log_path": str(log)},
                {"name": "unit (node:test)", "kind": "code_qa", "status": entry_status, "evidence_type": "executed",
                 "reason": "left to the check runner to avoid port clashes",
                 **({"exit_code": 0, "log_path": str(log)} if entry_status == "PASS" else {})}]})

    def test_entry_left_to_the_runner_counts_when_the_runner_passed_it(self):
        f = GateFixture()
        f.checks(); f.final()
        self.report(f, "NOT_RUN")
        _, g = f.gate()
        self.assertEqual(g["code_qa"]["status"], "PASS", g["code_qa"]["reason"])
        self.assertIn("executed by the check runner", g["code_qa"]["reason"])

    def test_entry_nobody_ran_still_fails(self):
        f = GateFixture()
        f.checks(); f.final()
        self.report(f, "NOT_RUN")
        rep = read_json(f.rd / "test-reports/code_qa.json")
        rep["checks"][1]["name"] = "visual regression"
        write(f.rd / "test-reports/code_qa.json", rep)
        _, g = f.gate()
        self.assertEqual(g["code_qa"]["status"], "NOT_RUN")

    def test_report_failed_only_for_follow_ups(self):
        f = GateFixture()
        f.checks(); f.final()
        self.report(f, "PASS", status="FAIL", issues=[review_issue("ISSUE-073", "low", source="code-qa-engineer")])
        _, g = f.gate()
        self.assertEqual(g["code_qa"]["status"], "PASS", g["code_qa"]["reason"])
        self.report(f, "PASS", status="FAIL", issues=[review_issue("ISSUE-074", "high", source="code-qa-engineer")])
        _, g = f.gate()
        self.assertEqual(g["code_qa"]["status"], "FAIL")


class ReverifyOnlyTests(unittest.TestCase):
    def test_a_second_re_verification_without_code_change_stops(self):
        f = GateFixture()
        f.checks(); f.final()
        self.report_not_run(f)
        f.gate()
        plan = dp.op_plan_repair(f.project, f.run, 1)
        self.assertFalse(plan["stop"], plan)
        self.assertEqual(plan["repair_tasks"], [], "iteration 1 only re-verifies")
        f.gate()
        stop = dp.op_plan_repair(f.project, f.run, 2)
        self.assertTrue(stop["stop"], stop)
        self.assertIn("re-verification without code changes", stop["reason"])

    def report_not_run(self, f):
        log = write(f.rd / "logs/qa.log", "ok")
        write(f.rd / "test-reports/code_qa.json", {
            "run_id": f.run, "agent": "code-qa-engineer", "kind": "code_qa", "source_fingerprint": f.fps()["prod"], "status": "FAIL",
            "summary": "s", "issues": [], "checks": [
                {"name": "lint", "kind": "code_qa", "status": "PASS", "evidence_type": "executed", "exit_code": 0, "log_path": str(log)},
                {"name": "visual regression", "kind": "code_qa", "status": "NOT_RUN", "evidence_type": "executed"}]})


if __name__ == "__main__":
    unittest.main()


class TargetedReverificationTests(unittest.TestCase):
    QA = ("code-qa-engineer", "browser-qa-engineer", "security-engineer")

    def fixture(self):
        f = GateFixture(features={"backend": True, "frontend": True})
        with sm.mutate(f.project, f.run) as m:
            m["selected_agents"] += [{"agent": a, "reason": "t"} for a in ("browser-qa-engineer", "security-engineer", "frontend-engineer")]
        for kind, agent in (("code_qa", "code-qa-engineer"), ("browser_qa", "browser-qa-engineer"), ("security", "security-engineer")):
            f.qa(kind=kind, agent=agent)
        return f

    def plan(self, f, repairers=("backend-engineer",), issues=(), failing=(), cfg=None):
        gate = {"seq": 4, "gates": [{"id": g, "status": "FAIL" if g in failing else "PASS", "mandatory": True}
                                    for g in ("code_qa", "browser_qa", "security_review")]}
        selected = {a for a in self.QA} | {"backend-engineer", "frontend-engineer"}
        return dp.plan_reverification(f.project, f.run, cfg or {"repair_reverification": "targeted"}, gate,
                                      list(issues) or [{"source_agent": "pipeline-operator", "category": "functional"}],
                                      [{"agent": a} for a in repairers], selected)

    def test_a_backend_fix_does_not_rerun_browser_qa(self):
        f = self.fixture()
        rerun, carried = self.plan(f)
        self.assertEqual(rerun, [])
        self.assertEqual(sorted(carried), ["browser_qa", "code_qa", "security"])
        self.assertEqual(sm.load_manifest(f.project, f.run)["qa_carried_over"]["browser_qa"]["agent"], "browser-qa-engineer")

    def test_reruns_follow_the_failure_the_field_and_the_finding(self):
        f = self.fixture()
        self.assertEqual(self.plan(f, repairers=("frontend-engineer",))[0], ["browser-qa-engineer"])
        self.assertEqual(self.plan(f, failing=("code_qa",))[0], ["code-qa-engineer"])
        self.assertEqual(self.plan(f, issues=[{"source_agent": "final-reviewer", "category": "security"}])[0], ["security-engineer"])
        self.assertEqual(self.plan(f, issues=[{"source_agent": "browser-qa-engineer", "category": "visual"}])[0], ["browser-qa-engineer"])
        self.assertEqual(self.plan(f, cfg={"repair_reverification": "full"})[0], sorted(self.QA))
        self.assertEqual(self.plan(f, issues=[{"source_agent": "final-reviewer", "category": "requirements"}])[0], ["code-qa-engineer"])
        self.assertEqual(self.plan(f, issues=[{"source_agent": "pipeline-operator", "category": "functional"}])[0], [],
                         "a failing check is re-proven by the runner")

    def test_gate_accepts_a_carried_report_only_with_fresh_checks(self):
        f = GateFixture()
        f.checks(); f.qa(); f.final()
        old = f.fps()["prod"]
        write(f.wt / "index.js", "module.exports = 2\n")
        dp.wm.commit_integration(f.wt, "repair")
        self.assertNotEqual(f.fps()["prod"], old, "the repair changed production code")
        f.final()
        _, g = f.gate()
        self.assertEqual(g["code_qa"]["status"], "NOT_RUN", "not carried: stale")
        with sm.mutate(f.project, f.run) as m:
            m["qa_carried_over"] = {"code_qa": {"agent": "code-qa-engineer", "fingerprint": old}}
        _, g = f.gate()
        self.assertEqual(g["code_qa"]["status"], "NOT_RUN", "checks are from the old revision: no carry-over")
        f.checks(); f.final()
        _, g = f.gate()
        self.assertEqual(g["code_qa"]["status"], "PASS", g["code_qa"]["reason"])
        self.assertIn("carried over", g["code_qa"]["reason"])


class ResumeAdviceTests(unittest.TestCase):
    def test_no_progress_stop_advises_against_more_iterations(self):
        from test_field_0_1_6 import cli
        f = GateFixture()
        sm.transition(f.project, f.run, "ANALYZING")
        sm.transition(f.project, f.run, "NEEDS_HUMAN_REVIEW", "no repairable issue after a re-verification without code changes; x")
        res = cli("resume", "--project", str(f.project), "--run", f.run)
        self.assertTrue(res["ok"], res)
        self.assertTrue(any("Do not raise max_repair_iterations" in w for w in res.get("warnings", [])), res)


class FingerprintRetryTests(unittest.TestCase):
    """INC-021: `git add -A` for the tree fingerprint died once with empty stderr on Windows right after checks."""

    def test_transient_git_add_failure_is_retried(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from dpcore import gitutil
        from dpcore.util import DPError
        d = Path(tempfile.mkdtemp())
        gitutil.git(d, "init", "-q")
        write(d / "app.py", "x = 1\n")
        expected = gitutil.tree_fingerprint(d)
        real, calls = gitutil.git, []

        def flaky(cwd, *args, **kw):
            if args[:2] == ("add", "-A"):
                calls.append(args)
                if len(calls) == 1:
                    raise DPError("git add -A failed (exit 128): ")
            return real(cwd, *args, **kw)

        with mock.patch.object(gitutil, "git", flaky), mock.patch.object(gitutil, "FINGERPRINT_RETRY_DELAY", 0):
            self.assertEqual(gitutil.tree_fingerprint(d), expected)
        self.assertEqual(len(calls), 2)

    def test_persistent_failure_still_raises_with_exit_code(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from dpcore import gitutil
        from dpcore.util import DPError
        d = Path(tempfile.mkdtemp())
        gitutil.git(d, "init", "-q")
        real = gitutil.git

        def broken(cwd, *args, **kw):
            if args[:2] == ("add", "-A"):
                return real(cwd, "add", "-A", "--", ":(nonsense)x", **kw)  # real git failure
            return real(cwd, *args, **kw)

        with mock.patch.object(gitutil, "git", broken), mock.patch.object(gitutil, "FINGERPRINT_RETRY_DELAY", 0):
            with self.assertRaisesRegex(DPError, r"failed \(exit \d+\)"):
                gitutil.tree_fingerprint(d)
