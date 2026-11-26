from pathlib import Path
import tempfile
import unittest

from scheduler import Scheduler, read_json, write_json


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.data, self.queue = self.root / "data", self.root / "queue"
        self.now = 2_000_000.0

    def scheduler(self):
        return Scheduler(self.data, self.queue, clock=lambda: self.now)

    def result(self, identity, success=True, completed=None):
        write_json(self.queue / "result.json", {
            "format": 1, "id": identity, "success": success,
            "completed_at": self.now if completed is None else completed,
            "summary": "test result",
        })

    def test_first_start_queues_immediately(self):
        service = self.scheduler()
        service.tick()
        self.assertEqual(read_json(self.queue / "request.json")["id"], service.state["pending"])

    def test_waits_24_hours_after_success(self):
        service = self.scheduler()
        service.state["last_success"] = self.now
        service.save()
        self.now += 86399
        self.scheduler().tick()
        self.assertFalse((self.queue / "request.json").exists())
        self.now += 1
        self.scheduler().tick()
        self.assertTrue((self.queue / "request.json").is_file())

    def test_overdue_restart_catches_up(self):
        service = self.scheduler()
        service.state["last_success"] = self.now - 90000
        service.save()
        restarted = self.scheduler()
        restarted.tick()
        self.assertIsNotNone(restarted.state["pending"])

    def test_pending_job_survives_restart_without_duplicate(self):
        service = self.scheduler()
        service.tick()
        identity = service.state["pending"]
        self.now += 90000
        restarted = self.scheduler()
        restarted.tick()
        self.assertEqual(restarted.state["pending"], identity)
        self.assertEqual(read_json(self.queue / "request.json")["id"], identity)

    def test_failure_does_not_advance_success_checkpoint(self):
        service = self.scheduler()
        service.tick()
        identity = service.state["pending"]
        self.result(identity, success=False)
        service.tick()
        self.assertEqual(service.state["last_success"], 0)
        self.assertEqual(service.state["failures"], 1)
        self.assertFalse((self.queue / "request.json").exists())
        self.now += 59
        service.tick()
        self.assertIsNone(service.state["pending"])
        self.now += 1
        service.tick()
        self.assertNotEqual(service.state["pending"], identity)

    def test_success_schedules_next_run_from_completion(self):
        service = self.scheduler()
        service.tick()
        self.now += 120
        self.result(service.state["pending"])
        service.tick()
        self.assertEqual(service.state["last_success"], self.now)
        self.assertIsNone(service.state["pending"])
        self.assertFalse((self.queue / "request.json").exists())

    def test_old_unconsumed_result_still_triggers_catch_up(self):
        service = self.scheduler()
        service.tick()
        identity = service.state["pending"]
        self.result(identity, completed=self.now)
        self.now += 90000
        restarted = self.scheduler()
        restarted.tick()
        self.assertNotEqual(restarted.state["pending"], identity)
        self.assertEqual(restarted.state["last_success"], self.now - 90000)

    def test_request_written_before_state_is_recovered(self):
        identity = "a" * 32
        write_json(self.queue / "request.json", {
            "format": 1, "action": "update", "id": identity, "created_at": self.now})
        service = self.scheduler()
        service.tick()
        self.assertEqual(service.state["pending"], identity)

    def test_completed_request_cleanup_is_idempotent(self):
        service = self.scheduler()
        service.tick()
        identity = service.state["pending"]
        self.result(identity)
        service.tick()
        write_json(self.queue / "request.json", {
            "format": 1, "action": "update", "id": identity, "created_at": self.now})
        self.result(identity)
        self.scheduler().tick()
        self.assertFalse((self.queue / "request.json").exists())

    def test_clock_rollback_does_not_delay_updates_forever(self):
        service = self.scheduler()
        service.state["last_success"] = self.now + 3600
        service.save()
        restarted = self.scheduler()
        restarted.tick()
        self.assertIsNotNone(restarted.state["pending"])


if __name__ == "__main__":
    unittest.main()
