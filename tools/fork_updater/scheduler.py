import argparse
import json
import math
import os
from pathlib import Path
import time
import uuid


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)


def read_json(path):
    if not path.exists():
        return None
    if path.stat().st_size > 65536:
        raise ValueError("State file is too large.")
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Scheduler:
    def __init__(self, data, queue, clock=time.time, interval=86400):
        self.data, self.queue, self.clock, self.interval = data, queue, clock, interval
        self.path = data / "state.json"
        self.state = read_json(self.path) or {
            "format": 1, "last_success": 0, "pending": None,
            "last_completed": None, "failures": 0, "next_retry": 0,
        }
        if self.state.get("format") != 1:
            raise ValueError("Unsupported scheduler state.")
        self.phase = None
        if not self.state.get("pending") and self.due():
            self.state["next_retry"] = 0

    def due(self):
        previous = self.state.get("last_success", 0)
        return not previous or self.clock() < previous or self.clock() - previous >= self.interval

    def save(self):
        self.state["heartbeat"] = self.clock()
        write_json(self.path, self.state)

    def cleanup(self, identity):
        for filename in ("request.json", "result.json", "progress.json"):
            path = self.queue / filename
            value = read_json(path)
            if value and value.get("id") == identity:
                path.unlink(missing_ok=True)

    def tick(self):
        request = read_json(self.queue / "request.json")
        if request and request.get("id") == self.state.get("last_completed"):
            self.cleanup(request["id"])
            request = None
        if not self.state.get("pending") and request:
            self.state["pending"] = request["id"]
            self.state["queued_at"] = request.get("created_at", self.clock())
        pending = self.state.get("pending")
        result = read_json(self.queue / "result.json")
        if pending and result and result.get("id") == pending:
            completed = result.get("completed_at")
            if not isinstance(completed, (float, int)) or not math.isfinite(completed):
                raise ValueError("Invalid worker completion time.")
            self.state["last_completed"] = pending
            self.state["pending"] = None
            if result.get("success") is True:
                self.state["last_success"] = min(completed, self.clock())
                self.state["failures"] = 0
                self.state["next_retry"] = 0
                self.state.pop("last_error", None)
                print("Update check completed:", result.get("summary", "success"), flush=True)
            else:
                failures = self.state.get("failures", 0) + 1
                delay = min(3600, 60 * 2 ** min(failures - 1, 6))
                self.state.update(failures=failures, next_retry=self.clock() + delay)
                self.state["last_error"] = str(result.get("summary", "Worker failed."))[:1000]
                print(f"Update check failed; retry in {delay}s:", self.state["last_error"], flush=True)
            self.save()
            self.cleanup(pending)
            pending = None
        if pending:
            if not request:
                write_json(self.queue / "request.json", {
                    "format": 1, "id": pending, "action": "update",
                    "created_at": self.state["queued_at"],
                })
            progress = read_json(self.queue / "progress.json")
            if progress and progress.get("id") == pending and progress.get("phase") != self.phase:
                self.phase = progress.get("phase")
                print("Windows build worker:", self.phase, flush=True)
        elif self.due() and self.clock() >= self.state.get("next_retry", 0):
            identity = uuid.uuid4().hex
            write_json(self.queue / "request.json", {
                "format": 1, "id": identity, "action": "update", "created_at": self.clock(),
            })
            self.state.update(pending=identity, queued_at=self.clock())
            print("Queued overdue update check:", identity, flush=True)
        self.save()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("/data"))
    parser.add_argument("--queue", type=Path, default=Path("/queue"))
    parser.add_argument("--health", action="store_true")
    args = parser.parse_args()
    if args.health:
        state = read_json(args.data / "state.json") or {}
        now = time.time()
        fresh = now - state.get("heartbeat", 0) < 300
        responsive = not state.get("pending") or now - state.get("queued_at", 0) < 21600
        raise SystemExit(0 if fresh and responsive else 1)
    scheduler = Scheduler(args.data, args.queue)
    while True:
        try:
            scheduler.tick()
        except (OSError, ValueError, KeyError) as error:
            print("Scheduler will retry after a state error:", type(error).__name__, flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
