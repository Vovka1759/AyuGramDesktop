import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile


def package(payload, packer, keys, output, base, counter, repository, private_key=None):
    if not 1016 < base <= 999999999 or not 0 < counter <= 0xFFFFFFFF:
        raise RuntimeError("Invalid base version or fork counter.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RuntimeError("Invalid GitHub repository.")
    payload = payload.resolve()
    packer = packer.resolve()
    keys = keys.resolve()
    output = output.resolve()
    if output == payload or output.is_relative_to(payload):
        raise RuntimeError("Update output must be outside the packaged application folder.")
    files = sorted(path for path in payload.rglob("*") if path.is_file())
    names = {path.relative_to(payload).as_posix() for path in files}
    if not {"AyuGram.exe", "Updater.exe"}.issubset(names):
        raise RuntimeError("Both AyuGram.exe and Updater.exe are required.")
    for path in files:
        relative = path.relative_to(payload)
        if path.is_symlink() or any(
            part.casefold() == "tdata" or "forceportable" in part.casefold()
            for part in relative.parts
        ):
            raise RuntimeError("Account data or symbolic links cannot be packaged.")
    filename = f"td-update-win-x64-{base}-canary-{counter}-private"
    portable = f"AyuGram-Windows-x64-fork-{base}-{counter}.zip"
    output.mkdir(parents=True, exist_ok=True)
    if any((output / name).exists() for name in (filename, portable, "updates.json")):
        raise RuntimeError("Publication files already exist; use a fresh output folder or counter.")
    with tempfile.TemporaryDirectory(prefix="ayugram-update-key-") as temporary:
        signing = private_key.resolve() if private_key else None
        if signing is None:
            value = os.environ.get("FORK_UPDATE_SIGNING_KEY", "")
            if not value:
                raise RuntimeError("FORK_UPDATE_SIGNING_KEY is not configured.")
            signing = Path(temporary) / "update-private.pem"
            signing.write_bytes(value.replace("\r\n", "\n").encode("utf-8"))
            signing.chmod(0o600)
        command = [
            str(packer), "-version", str(base), "-target", "win64",
            "-channel", "canary-private", "-counter", str(counter),
            "-keys-loc", str(keys), "-local-key", str(signing),
            "-local-key-id", "fork-update",
        ]
        for path in files:
            command.extend(("-path", str(path)))
        result = subprocess.run(command, cwd=output)
        if result.returncode:
            raise RuntimeError(f"Packer failed with exit code {result.returncode}.")
    update = output / filename
    if not update.is_file() or update.stat().st_size > 256 * 1024 * 1024:
        raise RuntimeError("The signed update is missing or exceeds the updater's size limit.")
    with zipfile.ZipFile(output / portable, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files:
            archive.write(path, path.relative_to(payload).as_posix())
    tag = f"fork-{base}-{counter}"
    feed = {
        "format": 1,
        "platforms": {
            "win64": {
                "version": str((base << 32) | counter),
                "url": f"https://github.com/{repository}/releases/download/{tag}/{filename}",
            },
        },
    }
    (output / "updates.json").write_bytes(
        json.dumps(feed, separators=(",", ":")).encode("utf-8"))
    return tag


def main():
    parser = argparse.ArgumentParser(description="Create a signed native update and a first-install ZIP.")
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--packer", type=Path, required=True)
    parser.add_argument("--keys", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--base", type=int, required=True)
    parser.add_argument("--counter", type=int, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--private-key", type=Path)
    args = parser.parse_args()
    try:
        tag = package(args.payload, args.packer, args.keys, args.output,
            args.base, args.counter, args.repository, args.private_key)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, str(error) + "\n")
    print("Signed publication prepared:", tag)


if __name__ == "__main__":
    main()
