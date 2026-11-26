import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import time


def run(openssl, *arguments):
    result = subprocess.run([openssl, *map(str, arguments)], capture_output=True)
    if result.returncode:
        raise RuntimeError("OpenSSL failed: " + result.stderr.decode(errors="replace"))
    return result.stdout


def public_key(openssl, private):
    der = run(openssl, "pkey", "-in", private, "-pubout", "-outform", "DER")
    if len(der) != 44 or der[:12] != bytes.fromhex("302a300506032b6570032100"):
        raise RuntimeError("Expected an Ed25519 key.")
    return base64.urlsafe_b64encode(der[-32:]).rstrip(b"=").decode("ascii")


def initialize(private_dir, public_dir, openssl):
    repo = Path(__file__).resolve().parents[2]
    private_dir = private_dir.resolve()
    public_dir = public_dir.resolve()
    if private_dir.is_relative_to(repo):
        raise RuntimeError("Private signing keys must be stored outside the repository.")
    root = private_dir / "root-private.pem"
    signing = private_dir / "update-private.pem"
    public = public_dir / "root-public.pem"
    manifest = public_dir / "manifest.min.json"
    signature = public_dir / "manifest.sig"
    if any(path.exists() for path in (public, manifest, signature)):
        if not all(path.is_file() for path in (root, signing, public, manifest, signature)):
            raise RuntimeError("Existing trust setup is incomplete; refusing to replace its keys.")
        actual = run(openssl, "pkey", "-in", root, "-pubout")
        if actual.replace(b"\r\n", b"\n") != public.read_bytes().replace(b"\r\n", b"\n"):
            raise RuntimeError("The existing root private key does not match the pinned public key.")
        document = json.loads(manifest.read_bytes())
        if document["keys"][0]["x"] != public_key(openssl, signing):
            raise RuntimeError("The existing update key does not match the pinned manifest.")
        run(openssl, "pkeyutl", "-verify", "-pubin", "-inkey", public,
            "-rawin", "-in", manifest, "-sigfile", signature)
        return
    if root.exists() or signing.exists():
        raise RuntimeError("Private keys already exist without public trust files; restore the setup.")
    private_dir.mkdir(parents=True, exist_ok=True)
    public_dir.mkdir(parents=True, exist_ok=True)
    run(openssl, "genpkey", "-algorithm", "ED25519", "-out", root)
    run(openssl, "genpkey", "-algorithm", "ED25519", "-out", signing)
    root.chmod(0o600)
    signing.chmod(0o600)
    public.write_bytes(run(openssl, "pkey", "-in", root, "-pubout")
        .replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    now = int(time.time())
    document = {
        "format": 1,
        "manifest_version": 1,
        "issued": now,
        "expires": now + 5 * 365 * 86400,
        "keys": [{
            "id": "fork-update",
            "alg": "Ed25519",
            "x": public_key(openssl, signing),
        }],
        "channels": {"canary-private": [["fork-update"]]},
        "revoked": [],
    }
    manifest.write_bytes(json.dumps(document, separators=(",", ":")).encode("utf-8"))
    run(openssl, "pkeyutl", "-sign", "-inkey", root,
        "-rawin", "-in", manifest, "-out", signature)
    run(openssl, "pkeyutl", "-verify", "-pubin", "-inkey", public,
        "-rawin", "-in", manifest, "-sigfile", signature)


def main():
    parser = argparse.ArgumentParser(description="Create isolated signing keys for this fork.")
    parser.add_argument("--private-dir", type=Path, default=Path(
        os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "share")))
        / "AyuGramFork" / "signing")
    parser.add_argument("--public-dir", type=Path,
        default=Path(__file__).resolve().parents[1] / "Resources" / "fork-update")
    parser.add_argument("--openssl", default=shutil.which("openssl")
        or r"C:\Program Files\Git\usr\bin\openssl.exe")
    args = parser.parse_args()
    try:
        initialize(args.private_dir, args.public_dir, args.openssl)
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        parser.exit(1, str(error) + "\n")
    print("Pinned public trust files:", args.public_dir.resolve())
    print("Private keys retained locally:", args.private_dir.resolve())
    print("GitHub secret FORK_UPDATE_SIGNING_KEY uses update-private.pem; keep root-private.pem offline.")


if __name__ == "__main__":
    main()
