# Automatic fork updates

The Windows x64 client checks this fork's GitHub Releases feed, downloads and
verifies signed updates in the background, and offers Restart to update.
Automatic updates can be disabled in Settings > Advanced. AyuGram Settings >
Other > Check for fork updates starts an immediate check.

Install the first updater-enabled build manually. An older build with the
Download fork updates button cannot install this change itself.

## Daily Docker job

The service in tools/fork_updater checks once every 24 hours after the last
successful check. Its named volume preserves that checkpoint across restarts.
When Docker starts after an overdue interval, it checks immediately. Failures
do not advance the checkpoint: retries start after one minute and back off to
one hour. Pending jobs survive restarts without creating parallel builds.

Docker Desktop must run for scheduling. The scheduler uses a local queue to
ask a Windows worker to build with the prepared MSVC dependencies. This split
allows the existing Linux Docker engine and other containers to keep running.
The scheduler has no network connection, signing keys or GitHub credentials.
The limited Windows login task AyuGramForkUpdateWorker starts the worker when
you sign in. Builds need this PC and its internet connection; clients can still
download already published releases while the PC is off.

The worker uses a separate tdesktop checkout beside Libraries and ThirdParty.
It fetches the fork and AyuGram/dev, merges upstream, and builds only when the
merged source differs from the published fork release. It runs the native
verification and packaging tests, signs an update locally, pushes normally,
then publishes a GitHub Release after all assets have uploaded to its draft.
Interrupted uploads reuse the saved build and draft. No force pushes occur.
Merge conflicts stop publication; resolve them in the fork and push the fix.
Dependency changes may require refreshing the prepared Windows libraries.

## Installation and operation

Prepare the Windows x64 Debug dependencies following building-win.md, configure
the app with your Telegram API credentials, and authenticate gh with repository
write access. Initialize the signing keys once:

    python Telegram/build/init_fork_updates.py

Install the local worker and configure the queue mount:

    powershell -NoProfile -ExecutionPolicy Bypass -File tools/fork_updater/install.ps1

Then start the scheduler:

    docker compose --project-name ayugram-fork-updater --project-directory tools/fork_updater up -d --build

Inspect its progress:

    docker logs --tail 30 ayugram-fork-updater
    Get-ScheduledTask -TaskName AyuGramForkUpdateWorker

Windows configuration, resumable plans and job logs live under
%LOCALAPPDATA%\AyuGramFork. worker-config.json contains local API configuration;
only its queue subfolder is mounted into Docker. The generated .env contains
only the queue path and is ignored by Git. To refresh installed worker scripts,
rerun the installer while the worker is idle, then restart its scheduled task.
Do not remove the Docker volume when recreating the container.

## Signing and versioning

The client reads this feed:
https://github.com/Vovka1759/AyuGramDesktop/releases/latest/download/updates.json

It accepts only fork-signed v2 packages with an Ed25519 update signature and a
root-signed manifest. The pinned public trust files are in
Telegram/Resources/fork-update. Upstream binary updates cannot replace custom
features. Invalid signatures, wrong platforms and non-newer versions fail.

Private keys stay in %LOCALAPPDATA%\AyuGramFork\signing, outside the repository.
Back up both keys privately; keep root-private.pem offline. Never commit or
upload either key. Never replace the root for an already installed client.
The initializer validates existing keys and refuses silent replacement.
The root-signed manifest expires after five years; renew it with the retained
root key and a higher manifest_version before expiry.

Each fork build has a positive uint32 counter, incremented beyond local state
and all existing fork release tags, including drafts. The upstream version
together with this counter identifies the native update. A local bootstrap
uses counter 1; do not reuse counters for different binaries.

Local packaging after building:

    python Telegram/build/package_fork_update.py --payload PAYLOAD --packer out/Debug/Packer.exe --keys Telegram/Resources/fork-update --output PUBLICATION --base BASE --counter COUNTER --repository Vovka1759/AyuGramDesktop --private-key PRIVATE_KEY

PAYLOAD contains AyuGram.exe, Updater.exe and required runtime files. Account
folders, symbolic links and overwriting publication files are rejected. Builds
are Windows x64 Debug with the C++ runtime linked statically.

## Checks

    out/Debug/test_update_verify.exe
    python Telegram/SourceFiles/test/fork_updates_test.py
    python -m unittest discover -s tools/fork_updater -p "test_*.py"

Packaging tests include an isolated native install/restart test that preserves
fixture account data. Scheduler tests cover downtime, restart recovery, retry
backoff and successful checkpoints. After publishing a higher fork counter,
the client should download it and show Restart to update.

An empty TDESKTOP_FORK_UPDATE_FEED CMake string restores upstream update
configuration. TDESKTOP_FORK_UPDATES_URL controls the manual fallback link
when automatic updating is explicitly disabled. For a different fork, change
the repository, feed and release URLs and initialize its own trust files before
the first installation.
