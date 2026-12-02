"""Şehri Seyret (INC-022): a mis-copied relay payload ended a run FAILED and lost three finished tasks."""
import base64
import json
import unittest

from helpers import task, write

import state_manager as sm
from dpcore.util import DPError, InputCorrupt, decode_b64_json, fnv1a32, read_json

from test_state_gate import new_run, walk


def payload(obj):
    raw = base64.b64encode(json.dumps(obj).encode("utf-8")).decode("ascii")
    return fnv1a32(raw) + "." + raw


class PayloadChecksumTests(unittest.TestCase):
    def test_checksummed_and_legacy_payloads_decode(self):
        obj = {"TASK-009": {"status": "COMPLETED", "summary": "İstanbul adaptörü yazıldı; şehir kameraları ğüöç"}}
        self.assertEqual(decode_b64_json(payload(obj)), obj)
        legacy = base64.b64encode(json.dumps(obj).encode()).decode()
        self.assertEqual(decode_b64_json(legacy), obj)

    def test_any_mis_copied_character_is_input_corrupt(self):
        good = payload({"TASK-011": {"status": "COMPLETED", "summary": "x" * 400}})
        dropped = good[:200] + good[201:]  # the field case: 2313 characters, one missing
        changed = good[:150] + ("A" if good[150] != "A" else "B") + good[151:]  # still decodes, wrong content
        for bad in (dropped, changed, good[:-4]):
            with self.assertRaises(InputCorrupt):
                decode_b64_json(bad)
        self.assertTrue(issubclass(InputCorrupt, DPError))


class ReopenAndFinishTests(unittest.TestCase):
    def _failed_run(self, reason):
        project, run = new_run()
        walk(project, run, "ANALYZING", "PLANNING", "DEVELOPING")
        sm.transition(project, run, "FAILED", reason)
        return project, run

    def test_framework_failure_reopens_as_blocked(self):
        project, run = self._failed_run("finish-tasks: invalid base64 JSON payload: Invalid base64-encoded string: "
                                        "number of data characters (2313) cannot be 1 more than a multiple of 4")
        self.assertTrue(sm.status(project, run)["reopenable"])
        res = sm.resume_check(project, run)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["reopened"])
        self.assertEqual(sm.load_manifest(project, run)["phase"], "BLOCKED")

    def test_project_verdicts_stay_terminal(self):
        project, run = self._failed_run("tasks not completed: TASK-003=FAILED")
        self.assertFalse(sm.status(project, run)["reopenable"])
        res = sm.resume_check(project, run)
        self.assertFalse(res["ok"])
        self.assertEqual(sm.load_manifest(project, run)["phase"], "FAILED")

    def test_finished_task_with_worktree_is_kept_for_finish(self):
        project, run = new_run()
        walk(project, run, "ANALYZING", "PLANNING", "DEVELOPING")
        rd = sm.run_dir(project, run)
        wt_done = project / ".devpipeline/worktrees" / run / "TASK-009"
        wt_open = project / ".devpipeline/worktrees" / run / "TASK-010"
        wt_done.mkdir(parents=True); wt_open.mkdir(parents=True)
        write(rd / "tasks.json", {"tasks": [task("TASK-009", status="RUNNING", worktree=str(wt_done)),
                                            task("TASK-010", status="RUNNING", owned=["b/"], worktree=str(wt_open))]})
        write(rd / "agent-results/TASK-009.json", {"task_id": "TASK-009", "status": "COMPLETED", "summary": "done"})
        with sm.mutate(project, run) as m:
            m["isolation"] = "worktree"
            m["tasks"] = {"TASK-009": {"status": "RUNNING", "attempt": 1}, "TASK-010": {"status": "RUNNING", "attempt": 1}}
        res = sm.resume_check(project, run)
        self.assertEqual(res["finish_tasks"], ["TASK-009"])
        self.assertEqual(res["reset_tasks"], ["TASK-010"])
        status = {t["id"]: t["status"] for t in read_json(rd / "tasks.json")["tasks"]}
        self.assertEqual(status, {"TASK-009": "RUNNING", "TASK-010": "PENDING"})


if __name__ == "__main__":
    unittest.main()
