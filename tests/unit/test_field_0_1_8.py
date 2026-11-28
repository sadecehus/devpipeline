"""Regression tests for the istanbul-reels repair-loop stall fixed in 0.1.8 (INC-018)."""
import unittest

from helpers import requirements, task, write

import devpipeline as dp
import report_generator
import state_manager as sm
from dpcore.dag import blocked_by_failure, ready_tasks
from dpcore.util import read_json

from test_field_0_1_6 import cli
from test_state_gate import GateFixture

LIVE_AC = {"id": "AC-002", "description": "live topic quality is scored by the real model", "verification_method": "ai_eval"}


def architect_issue(f, iid="ISSUE-090", acs=("AC-002",), fp="fp-live-eval"):
    """A requirement issue only the architect (and in the end the user) can settle, observed by the final reviewer."""
    with sm.mutate(f.project, f.run) as m:
        m["selected_agents"].append({"agent": "software-architect", "reason": "t"})
    issue = {"id": iid, "source_agent": "final-reviewer", "title": "AC-002 needs a live evaluation", "description": "needs credentials and cost approval",
             "severity": "medium", "category": "requirements", "assigned_agent": "software-architect", "blocking": True, "status": "OPEN",
             "requirement_ids": ["REQ-001"], "acceptance_criteria": list(acs), "affected_files": []}
    rv = read_json(f.rd / "reviews/final_review.json")
    rv.update({"approved": False, "status": "BLOCKED", "blocking_issues": [issue]})
    write(f.rd / "reviews/final_review.json", rv)


class RepairOrderingTests(unittest.TestCase):
    def fixture(self):
        f = GateFixture("test('bad', () => assert.strictEqual(1, 2))\n", req=requirements(extra_ac=LIVE_AC))
        f.checks(); f.qa(); f.final()
        architect_issue(f)
        f.gate()
        return f

    def test_repairs_wait_for_the_architect_but_never_inherit_its_block(self):
        f = self.fixture()
        plan = dp.op_plan_repair(f.project, f.run, 1)
        self.assertFalse(plan["stop"], plan)
        by_agent = {t["agent"]: t for t in plan["repair_tasks"]}
        arch, fix = by_agent["software-architect"], by_agent["backend-engineer"]
        self.assertEqual(fix["deps"], [])
        self.assertEqual(fix["after"], [arch["id"]])
        tasks = read_json(f.rd / "tasks.json")["tasks"]
        self.assertNotIn(fix["id"], ready_tasks(tasks, [], 5), "waits while the architect is still pending")
        for t in tasks:
            if t["id"] == arch["id"]:
                t["status"] = "BLOCKED"
        self.assertNotIn(fix["id"], blocked_by_failure(tasks), "a blocked architect does not block the repair")
        self.assertIn(fix["id"], ready_tasks(tasks, [], 5))

    def test_needs_input_parks_the_issue_until_resume(self):
        f = self.fixture()
        plan = dp.op_plan_repair(f.project, f.run, 1)
        arch = next(t for t in plan["repair_tasks"] if t["agent"] == "software-architect")
        arch_task = next(t for t in read_json(f.rd / "tasks.json")["tasks"] if t["id"] == arch["id"])
        dp.park_for_user(f.project, f.run, arch_task, "Option A: supply ANTHROPIC_API_KEY; option B: waive AC-002")
        # the fixable failure is gone; only the user decision remains
        write(f.wt / "test" / "a.test.js", "const test = require('node:test')\nconst assert = require('node:assert')\n"
                                            "test('ok', () => assert.ok(true))\n")
        dp.wm.commit_integration(f.wt, "fix")
        with sm.mutate(f.project, f.run) as m:
            m["counters"]["repair_iterations"] = 1
        f.checks(); f.qa(); f.final(); architect_issue(f); f.gate()
        stop = dp.op_plan_repair(f.project, f.run, 2)
        self.assertTrue(stop["stop"], stop)
        self.assertIn("waiting for your decision", stop["reason"])
        self.assertIn("waived_acceptance_criteria", stop["reason"])
        self.assertTrue(stop["awaiting_user"])
        self.assertFalse([t for t in read_json(f.rd / "tasks.json")["tasks"] if t.get("repair_iteration") == 2],
                         "no new architect task is planned for the parked issue")
        sm.transition(f.project, f.run, "NEEDS_HUMAN_REVIEW", "x")
        res = cli("resume", "--project", str(f.project), "--run", f.run, "--overrides-json", '{"max_repair_iterations": 6}')
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["awaiting_user_cleared"], stop["awaiting_user"])
        self.assertNotIn("awaiting_user", sm.load_manifest(f.project, f.run))

    def test_resume_warns_when_the_repair_budget_is_spent(self):
        f = GateFixture()
        with sm.mutate(f.project, f.run) as m:
            m["counters"]["repair_iterations"] = 5
        sm.transition(f.project, f.run, "ANALYZING")
        sm.transition(f.project, f.run, "NEEDS_HUMAN_REVIEW", "repair budget exhausted")
        res = cli("resume", "--project", str(f.project), "--run", f.run)
        self.assertTrue(res["ok"], res)
        self.assertTrue(any("max_repair_iterations" in w for w in res.get("warnings", [])), res)


class WaiverTests(unittest.TestCase):
    def test_waived_criterion_does_not_block_and_is_reported_as_waived(self):
        f = GateFixture(req=requirements(extra_ac=LIVE_AC))
        f.checks(); f.qa(); f.final()
        architect_issue(f)
        res, g = f.gate()
        self.assertEqual(g["requirements_coverage"]["status"], "FAIL")
        self.assertEqual(g["final_review"]["status"], "FAIL")
        self.assertTrue(res["blocking_issue_ids"])
        with sm.mutate(f.project, f.run) as m:
            m["config"]["waived_acceptance_criteria"] = {"AC-002": "no API key; the request makes live evaluation conditional"}
        res, g = f.gate()
        self.assertEqual(g["requirements_coverage"]["status"], "PASS", g["requirements_coverage"]["reason"])
        self.assertEqual(g["final_review"]["status"], "PASS", g["final_review"]["reason"])
        self.assertEqual(g["open_blocking_issues"]["status"], "PASS", g["open_blocking_issues"]["reason"])
        self.assertEqual(res["blocking_issue_ids"], [])
        rows = report_generator.classify(read_json(f.project / ".devpipeline/requirements.json"), read_json(f.rd / "tasks.json")["tasks"],
                                         read_json(f.rd / "reviews/final_review.json"), f.fps()["code"], {"AC-002": "x"})
        self.assertIn(("AC-002", "WAIVED"), rows[0]["acs"])

    def test_waiver_is_validated_and_refreshable_on_resume(self):
        f = GateFixture()
        sm.transition(f.project, f.run, "ANALYZING")
        sm.transition(f.project, f.run, "NEEDS_HUMAN_REVIEW", "x")
        bad = cli("resume", "--project", str(f.project), "--run", f.run, "--overrides-json", '{"waived_acceptance_criteria": {"live": "x"}}')
        self.assertFalse(bad["ok"])
        res = cli("resume", "--project", str(f.project), "--run", f.run, "--overrides-json",
                  '{"waived_acceptance_criteria": {"AC-001": "user decision"}}')
        self.assertTrue(res["ok"], res)
        ctx = cli("context", "--project", str(f.project), "--run", f.run)
        self.assertEqual(ctx["config"]["waived_acceptance_criteria"], {"AC-001": "user decision"})


class SharedSuiteEvidenceTests(unittest.TestCase):
    def test_per_criterion_entries_share_the_suite_exit_code(self):
        f = GateFixture(features={"backend": True, "frontend": True})
        f.checks(); f.qa(); f.final()
        log = write(f.rd / "logs" / "browser_qa_e2e.log", "99 passed")
        report = {"run_id": f.run, "agent": "browser-qa-engineer", "kind": "browser_qa", "source_fingerprint": f.fps()["prod"],
                  "status": "PASS", "issues": [], "summary": "s", "checks": [
                      {"name": "suite", "kind": "e2e", "status": "PASS", "evidence_type": "executed", "exit_code": 0, "log_path": "logs/browser_qa_e2e.log"},
                      {"name": "AC-001 journey covered by suite", "kind": "e2e", "status": "PASS", "evidence_type": "executed",
                       "log_path": "logs/browser_qa_e2e.log"}]}
        write(f.rd / "test-reports" / "browser_qa.json", report)
        self.assertTrue(log.exists())
        _, g = f.gate()
        self.assertNotIn("without exit code 0", g["browser_qa"].get("reason", ""), g["browser_qa"])
        report["checks"][1]["log_path"] = "logs/other.log"  # a PASS that names no executed run is still not evidence
        write(f.rd / "logs" / "other.log", "ok")
        write(f.rd / "test-reports" / "browser_qa.json", report)
        _, g = f.gate()
        self.assertIn("without exit code 0", g["browser_qa"]["reason"])


if __name__ == "__main__":
    unittest.main()
