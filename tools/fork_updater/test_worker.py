import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from scheduler import write_json
from worker import Pipeline


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.build = self.root / "build-root"
        self.build.mkdir()
        self.config = {
            "repository": "owner/fork", "branch": "dev",
            "state_root": str(self.root), "build_root": str(self.build),
        }
        self.pipeline = Pipeline(self.config, "a" * 32, io.BytesIO())

    def test_unowned_checkout_is_never_modified(self):
        checkout = self.build / "tdesktop"
        checkout.mkdir()
        valuable = checkout / "keep.txt"
        valuable.write_text("keep", encoding="utf-8")
        self.pipeline.command = Mock()
        with self.assertRaisesRegex(RuntimeError, "not owned"):
            self.pipeline.prepare()
        self.pipeline.command.assert_not_called()
        self.assertEqual(valuable.read_text(encoding="utf-8"), "keep")

    def test_another_repository_marker_is_rejected(self):
        write_json(self.build / ".ayugram-ci-checkout", {"repository": "someone/else"})
        self.pipeline.command = Mock()
        with self.assertRaisesRegex(RuntimeError, "another repository"):
            self.pipeline.prepare()
        self.pipeline.command.assert_not_called()

    def test_published_source_skips_build_and_push(self):
        commit = "b" * 40
        self.pipeline.prepare = Mock(return_value=commit)
        self.pipeline.command = Mock(return_value=json.dumps([[{
            "draft": False, "prerelease": False, "tag_name": "fork-7002009-1",
        }]]))
        self.pipeline.api = Mock(return_value={"sha": commit})
        self.pipeline.git = Mock()
        self.assertIn("no build", self.pipeline.run())
        self.pipeline.git.assert_not_called()
        self.assertEqual(self.pipeline.command.call_count, 1)
        self.assertFalse((self.root / "counter.json").exists())


if __name__ == "__main__":
    unittest.main()
