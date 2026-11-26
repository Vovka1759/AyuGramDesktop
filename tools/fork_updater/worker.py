import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from scheduler import read_json, write_json


TAG = re.compile(r"^fork-(\d+)-(\d+)$")


class Pipeline:
    def __init__(self, config, identity, log):
        self.config, self.identity, self.log = config, identity, log
        self.repository = config["repository"]
        self.root = Path(config["state_root"])
        self.queue = self.root / "queue"
        self.checkout = Path(config["build_root"]) / "tdesktop"
        self.environment = dict(os.environ, GH_PROMPT_DISABLED="1",
            GIT_TERMINAL_PROMPT="0", GIT_HTTP_LOW_SPEED_LIMIT="1024", GIT_HTTP_LOW_SPEED_TIME="120")

    def phase(self, message):
        write_json(self.queue / "progress.json", {
            "format": 1, "id": self.identity, "phase": message, "time": time.time()})
        print(message, flush=True)

    def command(self, args, label, cwd=None, capture=False, network=False, env=None):
        result = subprocess.run(args, cwd=cwd or self.checkout, env=env or self.environment,
            stdout=subprocess.PIPE if capture else self.log,
            stderr=subprocess.PIPE if capture else subprocess.STDOUT,
            text=capture, timeout=3600 if network else None)
        if result.returncode:
            if capture:
                self.log.write((result.stderr or "").encode("utf-8", errors="replace"))
                self.log.flush()
            raise RuntimeError(f"{label} failed (exit {result.returncode}); see the Windows job log.")
        return result.stdout.strip() if capture else None

    def api(self, path):
        raw = self.command(["gh", "api", path], "GitHub request", capture=True, network=True)
        return json.loads(raw)

    def git(self, *arguments, capture=False):
        return self.command(["git", *arguments], "Git operation", capture=capture, network=True)

    def prepare(self):
        build_root = Path(self.config["build_root"]).resolve()
        expected = build_root / "tdesktop"
        if self.checkout.resolve() != expected:
            raise RuntimeError("Invalid dedicated checkout path.")
        marker = build_root / ".ayugram-ci-checkout"
        if self.checkout.exists() and not marker.exists():
            raise RuntimeError("Existing tdesktop folder is not owned by the update worker.")
        if marker.exists():
            ownership = read_json(marker)
            if ownership.get("repository") != self.repository:
                raise RuntimeError("Build folder belongs to another repository.")
        else:
            write_json(marker, {"repository": self.repository})
        if not self.checkout.exists():
            self.command(["git", "clone", "--no-tags", "--single-branch", "--branch",
                self.config["branch"], "https://github.com/" + self.repository + ".git",
                str(self.checkout)], "Initial fork checkout", cwd=build_root, network=True)
        if not (self.checkout / ".git").is_dir():
            raise RuntimeError("Dedicated checkout is incomplete; restore it before retrying.")
        if (self.checkout / ".git" / "MERGE_HEAD").exists():
            self.git("merge", "--abort")
        self.git("diff", "--quiet", "--ignore-submodules=all")
        self.git("diff", "--cached", "--quiet", "--ignore-submodules=all")
        if self.git("ls-files", "--others", "--exclude-standard", capture=True):
            raise RuntimeError("Unexpected untracked files in the dedicated build checkout.")
        self.git("fetch", "--no-tags", "origin", self.config["branch"])
        self.origin = self.git("rev-parse", "origin/" + self.config["branch"], capture=True)
        self.git("fetch", "--no-tags", "https://github.com/AyuGram/AyuGramDesktop.git", "dev")
        self.upstream = self.git("rev-parse", "FETCH_HEAD", capture=True)
        plan = read_json(self.root / "plan.json")
        head = self.git("rev-parse", "HEAD", capture=True)
        if (plan and plan["commit"] == head and plan["upstream"] == self.upstream
                and self.origin in (plan["origin"], plan["commit"])):
            return head
        self.git("checkout", "-B", "ayugram-automatic-update", "origin/" + self.config["branch"])
        try:
            self.git("-c", "user.name=AyuGram update worker",
                "-c", "user.email=ayugram-updater@users.noreply.github.com",
                "merge", "--no-edit", self.upstream)
        except RuntimeError:
            if (self.checkout / ".git" / "MERGE_HEAD").exists():
                self.git("merge", "--abort")
            raise RuntimeError("Upstream merge failed. Resolve the conflict in your fork before retrying.")
        return self.git("rev-parse", "HEAD", capture=True)

    def run(self):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repository):
            raise RuntimeError("Invalid repository configuration.")
        self.phase("Checking the fork and merging upstream")
        commit = self.prepare()
        if not re.fullmatch("[0-9a-f]{40}", commit):
            raise RuntimeError("Invalid merged source commit.")
        releases = json.loads(self.command(["gh", "api", "--paginate", "--slurp",
            f"repos/{self.repository}/releases?per_page=100"],
            "Release history", capture=True, network=True))
        releases = [release for page in releases for release in page]
        published = next((release for release in releases if not release["draft"]
            and not release["prerelease"] and TAG.fullmatch(release["tag_name"])), None)
        if published:
            latest = self.api(f"repos/{self.repository}/commits/{published['tag_name']}")["sha"]
            if latest == commit:
                return "Already current; no build was needed."
        version = re.search(r"(?m)^AppVersion\s+(\d+)\s*$",
            (self.checkout / "Telegram" / "build" / "version").read_text(encoding="utf-8"))
        if not version:
            raise RuntimeError("Cannot read the source version.")
        base = int(version[1])
        if published and base < int(TAG.fullmatch(published["tag_name"])[1]):
            raise RuntimeError("Refusing to publish an older upstream base version.")
        plan = read_json(self.root / "plan.json")
        if not plan or plan["commit"] != commit:
            previous = read_json(self.root / "counter.json") or {"counter": 0}
            counters = [int(TAG.fullmatch(r["tag_name"])[2]) for r in releases if TAG.fullmatch(r["tag_name"])]
            counter = max([previous["counter"], *counters]) + 1
            if counter > 0xFFFFFFFF:
                raise RuntimeError("The fork build counter is exhausted.")
            write_json(self.root / "counter.json", {"counter": counter})
            attempt = self.root / "builds" / uuid.uuid4().hex
            attempt.mkdir(parents=True)
            plan = {
                "commit": commit, "origin": self.origin, "upstream": self.upstream,
                "counter": counter, "base": base, "attempt": str(attempt),
            }
            write_json(self.root / "plan.json", plan)
        counter = plan["counter"]
        attempt = Path(plan["attempt"]).resolve()
        if not attempt.is_relative_to((self.root / "builds").resolve()):
            raise RuntimeError("Invalid saved build path.")
        self.phase(f"Preparing source dependencies for fork build {counter}")
        self.git("submodule", "sync", "--recursive")
        self.git("submodule", "update", "--init", "--recursive", "--jobs", "8")
        environment = dict(self.environment,
            TDESKTOP_API_ID=str(self.config["api_id"]), TDESKTOP_API_HASH=self.config["api_hash"],
            FORK_UPDATES_URL=f"https://github.com/{self.repository}/releases/latest",
            FORK_UPDATE_FEED=f"https://github.com/{self.repository}/releases/latest/download/updates.json")
        try:
            build = read_json(attempt / "build.json")
        except ValueError:
            build = None
        if not build:
            self.phase(f"Building and testing Windows Debug fork #{counter}")
            builder = self.checkout / "Telegram" / "build" / "build_fork.ps1"
            self.command(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(builder), "-CheckoutPath", str(self.checkout), "-Commit", commit,
                "-Counter", str(counter), "-WorkDirectory", str(attempt)],
                "Native build and tests", env=environment)
            build = read_json(attempt / "build.json")
        if build["base"] != base or build["counter"] != counter or build["commit"] != commit:
            raise RuntimeError("Build metadata does not match the requested source.")
        if not plan.get("publication"):
            self.phase("Signing the verified update package")
            script = self.checkout / "Telegram" / "build" / "package_fork_update.py"
            publication = attempt / ("publication-" + uuid.uuid4().hex)
            self.command([self.config["python"], str(script), "--payload", build["package"],
                "--packer", build["packer"], "--keys", build["keys"], "--output", str(publication),
                "--base", str(base), "--counter", str(counter), "--repository", self.repository,
                "--private-key", self.config["signing_key"]], "Signing and packaging")
            plan["publication"] = str(publication)
            write_json(self.root / "plan.json", plan)
        publication = Path(plan["publication"]).resolve()
        if not publication.is_relative_to(attempt):
            raise RuntimeError("Invalid saved publication path.")
        self.phase("Publishing the signed fork release")
        self.git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
            "push", "origin", "HEAD:refs/heads/" + self.config["branch"])
        tag = f"fork-{base}-{counter}"
        notes = attempt / "release-notes.txt"
        notes.write_text(
            f"Signed Windows x64 Debug build of the personal AyuGram fork.\n\n"
            f"Source: {commit}\n\n"
            "The client verifies and downloads the native update, then installs it on restart.\n",
            encoding="utf-8")
        assets = [str(path) for path in sorted(publication.iterdir()) if path.is_file()]
        existing = next((release for release in releases if release["tag_name"] == tag), None)
        if existing:
            if not existing["draft"] or existing["target_commitish"] != commit:
                raise RuntimeError("Refusing to replace an existing release or a different source.")
            self.command(["gh", "release", "upload", tag, *assets, "--repo", self.repository,
                "--clobber"], "Resume draft release upload", network=True)
        else:
            self.command(["gh", "release", "create", tag, *assets, "--repo", self.repository,
                "--draft", "--target", commit, "--title", f"AyuGram fork #{counter}",
                "--notes-file", str(notes)], "Draft release upload", network=True)
        self.command(["gh", "release", "edit", tag, "--repo", self.repository,
            "--draft=false", "--latest"], "Release publication", network=True)
        (self.root / "plan.json").unlink(missing_ok=True)
        return f"Published fork #{counter}: https://github.com/{self.repository}/releases/tag/{tag}"


def main():
    import msvcrt
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = read_json(args.config)
    root = Path(config["state_root"])
    queue = root / "queue"
    queue.mkdir(parents=True, exist_ok=True)
    lock = (root / "worker.lock").open("a+b")
    lock.write(b"0")
    lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        print("The Windows update worker is already running.", flush=True)
        return
    while True:
        try:
            request = read_json(queue / "request.json")
            result = read_json(queue / "result.json")
            if not request or (result and result.get("id") == request.get("id")):
                time.sleep(5)
                continue
            identity = request.get("id", "")
            if request.get("format") != 1 or request.get("action") != "update" or not re.fullmatch("[0-9a-f]{32}", identity):
                print("Ignoring an invalid queue request.", flush=True)
                time.sleep(5)
                continue
            logs = root / "logs"
            logs.mkdir(exist_ok=True)
            with (logs / f"job-{identity}.log").open("ab", buffering=0) as log:
                try:
                    summary = Pipeline(config, identity, log).run()
                    success = True
                except Exception as error:
                    summary, success = str(error)[:1000], False
                    print("Update attempt failed:", summary, flush=True)
            write_json(queue / "result.json", {
                "format": 1, "id": identity, "success": success,
                "summary": summary, "completed_at": time.time(),
            })
        except (OSError, ValueError, KeyError) as error:
            print("Worker will retry after a queue error:", type(error).__name__, flush=True)
        time.sleep(5)


if __name__ == "__main__":
    main()
