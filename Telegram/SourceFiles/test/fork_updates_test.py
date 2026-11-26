import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
import zipfile


REPO = Path(__file__).resolve().parents[3]


def load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "Telegram" / "build" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("init_fork_updates")
publisher = load("package_fork_update")
OPENSSL = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"
PACKER = Path(os.environ.get("FORK_TEST_PACKER", REPO / "out" / "Debug" / "Packer.exe"))
UPDATER = PACKER.parent / "Updater.exe"


class ForkUpdatesTest(unittest.TestCase):
    def setUp(self):
        if not Path(OPENSSL).is_file():
            self.skipTest("OpenSSL is required.")
        self.temporary = tempfile.TemporaryDirectory(prefix="ayugram-update-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.private = self.root / "private"
        self.public = self.root / "public"
        setup.initialize(self.private, self.public, OPENSSL)
        self.payload = self.root / "payload"
        self.payload.mkdir()
        (self.payload / "AyuGram.exe").write_bytes(b"new application fixture")
        (self.payload / "Updater.exe").write_bytes(b"updater fixture")

    def test_initialization_preserves_keys(self):
        before = {p.name: p.read_bytes() for p in self.private.iterdir()}
        trust = {p.name: p.read_bytes() for p in self.public.iterdir()}
        setup.initialize(self.private, self.public, OPENSSL)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.private.iterdir()})
        self.assertEqual(trust, {p.name: p.read_bytes() for p in self.public.iterdir()})
        (self.private / "update-private.pem").unlink()
        with self.assertRaises(RuntimeError):
            setup.initialize(self.private, self.public, OPENSSL)
        self.assertEqual(trust, {p.name: p.read_bytes() for p in self.public.iterdir()})

    def package(self, output="publication", key=None):
        if not PACKER.is_file():
            self.skipTest("Build the native Packer before running package tests.")
        destination = self.root / output
        tag = publisher.package(
            self.payload, PACKER, self.public, destination,
            7002009, 101, "owner/fork", key or self.private / "update-private.pem")
        return destination, tag

    def test_signed_package_and_feed(self):
        destination, tag = self.package()
        self.assertEqual(tag, "fork-7002009-101")
        feed = json.loads((destination / "updates.json").read_bytes())
        entry = feed["platforms"]["win64"]
        self.assertEqual(entry["version"], str((7002009 << 32) | 101))
        self.assertTrue(entry["url"].startswith(
            "https://github.com/owner/fork/releases/download/" + tag + "/"))
        packed = (destination / entry["url"].rsplit("/", 1)[-1]).read_bytes()
        self.assertEqual(packed[:11], b"TDUP\x02\x00\x00\x00\x03\x00\x01")
        self.assertEqual(struct.unpack_from("<Q", packed, 11)[0], (7002009 << 32) | 101)
        offset = 27

        def read_blob():
            nonlocal offset
            size = struct.unpack_from("<I", packed, offset)[0]
            offset += 4
            value = packed[offset:offset + size]
            offset += size
            return value

        manifest = read_blob()
        region = packed[:offset]
        root_signature = read_blob()
        self.assertEqual(struct.unpack_from("<I", packed, offset)[0], 1)
        offset += 4
        self.assertEqual(read_blob(), b"fork-update")
        package_signature = read_blob()
        payload = read_blob()
        self.assertEqual(offset, len(packed))
        (self.root / "manifest").write_bytes(manifest)
        (self.root / "root.sig").write_bytes(root_signature)
        setup.run(OPENSSL, "pkeyutl", "-verify", "-pubin", "-inkey",
            self.public / "root-public.pem", "-rawin", "-in",
            self.root / "manifest", "-sigfile", self.root / "root.sig")
        key = json.loads(manifest)["keys"][0]["x"]
        raw_key = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
        (self.root / "key.der").write_bytes(
            bytes.fromhex("302a300506032b6570032100") + raw_key)
        setup.run(OPENSSL, "pkey", "-pubin", "-inform", "DER",
            "-in", self.root / "key.der", "-out", self.root / "key.pem")
        (self.root / "input").write_bytes(region + hashlib.sha256(payload).digest())
        (self.root / "package.sig").write_bytes(package_signature)
        setup.run(OPENSSL, "pkeyutl", "-verify", "-pubin", "-inkey",
            self.root / "key.pem", "-rawin", "-in", self.root / "input",
            "-sigfile", self.root / "package.sig")
        (self.root / "input").write_bytes(region + hashlib.sha256(payload + b"tamper").digest())
        with self.assertRaises(RuntimeError):
            setup.run(OPENSSL, "pkeyutl", "-verify", "-pubin", "-inkey",
                self.root / "key.pem", "-rawin", "-in", self.root / "input",
                "-sigfile", self.root / "package.sig")
        archive = next(destination.glob("*.zip"))
        with zipfile.ZipFile(archive) as portable:
            self.assertEqual(set(portable.namelist()), {"AyuGram.exe", "Updater.exe"})

    def test_account_data_rejected(self):
        (self.payload / "tdata").mkdir()
        (self.payload / "tdata" / "account").write_bytes(b"must stay local")
        with self.assertRaises(RuntimeError):
            self.package()

    def test_wrong_signing_key_rejected(self):
        wrong = self.root / "wrong.pem"
        setup.run(OPENSSL, "genpkey", "-algorithm", "ED25519", "-out", wrong)
        with self.assertRaises(RuntimeError):
            self.package(key=wrong)

    def test_publication_cannot_be_overwritten(self):
        self.package()
        with self.assertRaises(RuntimeError):
            self.package()

    def test_native_install_and_restart_preserves_account(self):
        compiler = shutil.which("cl")
        if os.name != "nt" or not compiler or not UPDATER.is_file():
            self.skipTest("Build Updater and run from x64 Native Tools for the installation test.")
        source = self.root / "client.cpp"
        source.write_text(
            "#include <windows.h>\n"
            "#include <array>\n"
            "#include <filesystem>\n"
            "#include <fstream>\n"
            "int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) {\n"
            "  auto path = std::array<wchar_t, 32768>();\n"
            "  if (!GetModuleFileNameW(nullptr, path.data(), DWORD(path.size()))) return 1;\n"
            "  auto file = std::ofstream(std::filesystem::path(path.data()).parent_path() / L\"restarted.txt\");\n"
            "  file << \"restarted\";\n"
            "  return file ? 0 : 1;\n"
            "}\n",
            encoding="utf-8")
        fixture = self.root / "fixture.exe"
        subprocess.run([
            compiler, "/nologo", "/std:c++17", "/EHsc", "/MTd", "/Od",
            str(source), "/Fe:" + str(fixture), "/Fo:" + str(self.root / "fixture.obj"),
            "/link", "/SUBSYSTEM:WINDOWS",
        ], cwd=self.root, capture_output=True, check=True)
        installation = self.root / "installation"
        installation.mkdir()
        self.assertTrue(installation.resolve().is_relative_to(self.root.resolve()))
        shutil.copy2(UPDATER, installation / "Updater.exe")
        current = installation / "AyuGram.exe"
        current.write_bytes(b"old application")
        account = installation / "tdata" / "account"
        account.parent.mkdir()
        account.write_bytes(b"account must be preserved")
        ready = installation / "tupdates" / "temp"
        (ready / "tdata").mkdir(parents=True)
        shutil.copy2(fixture, ready / "AyuGram.exe")
        (ready / "ready").write_bytes(b"1")
        (ready / "tdata" / "version").write_bytes(
            struct.pack("<IQ", 0x7FFFFFFE, (7002009 << 32) | 101))
        subprocess.run([str(installation / "Updater.exe"), "-update",
            "-workdir", str(installation)], cwd=installation, timeout=20, check=True)
        marker = installation / "restarted.txt"
        deadline = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(current.read_bytes(), fixture.read_bytes())
        self.assertEqual(account.read_bytes(), b"account must be preserved")
        self.assertTrue(marker.is_file(), "Updater must restart the installed client.")


if __name__ == "__main__":
    unittest.main()
