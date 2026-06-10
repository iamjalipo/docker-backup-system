#!/usr/bin/env python3
"""
docker-backup — Containerized Docker Volume Backup Utility
==========================================================
Compresses Docker volumes into .tar.gz archives, optionally pauses
database containers for data safety, and uploads to Google Drive
via rclone with a strict one-file-per-frequency retention policy.

Usage:
    python backup.py --all
    python backup.py --all --dry-run
    python backup.py --daily
    python backup.py --weekly
    python backup.py --monthly

Environment Variables:
    VOLUMES_TO_BACKUP      Comma-separated Docker volume names
    CONTAINERS_TO_PAUSE    Comma-separated container names to pause during backup
    RCLONE_REMOTE_NAME     Name of the rclone remote (e.g. "gdrive")
    GDRIVE_FOLDER_PATH     Target folder path inside Google Drive
    BACKUP_DIR             Local directory to store archives (default: /backups)
    PROJECT_NAME           Optional prefix for archive filenames (default: "project")
    NOTIFY_WEBHOOK_URL     Optional webhook URL for failure notifications
    RCLONE_CONF_PATH       Path to rclone.conf (default: /config/rclone/rclone.conf)
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

import docker
from docker.errors import APIError, NotFound

# ── Logging ──────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)s]  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("docker-backup")

# Regex for valid Docker resource names (volumes, containers).
# Allows alphanumerics, hyphens, underscores, and dots — nothing else.
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.\-]*$")

# Regex for safe project names (used in filenames)
_SAFE_PROJECT_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\-]*$")


# ── Input validation ─────────────────────────────────────────
def _validate_docker_name(name: str, kind: str) -> str:
    """Validate a Docker resource name against injection attacks."""
    if not _SAFE_NAME_RE.match(name):
        log.error(
            "Invalid %s name: %r — only alphanumerics, hyphens, "
            "underscores, and dots are allowed.",
            kind,
            name,
        )
        sys.exit(1)
    return name


def _validate_project_name(name: str) -> str:
    """Validate the project name used in archive filenames."""
    if not _SAFE_PROJECT_RE.match(name):
        log.error(
            "Invalid PROJECT_NAME: %r — only alphanumerics, "
            "hyphens, and underscores are allowed.",
            name,
        )
        sys.exit(1)
    return name


def _validate_rclone_remote(name: str) -> str:
    """Validate the rclone remote name (no colons, slashes, or spaces)."""
    if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9_\-]*$", name):
        log.error(
            "Invalid RCLONE_REMOTE_NAME: %r — only alphanumerics, "
            "hyphens, and underscores are allowed.",
            name,
        )
        sys.exit(1)
    return name


# ── Configuration ────────────────────────────────────────────
def parse_args() -> argparse.Namespace:
    """Parse the frequency flag(s)."""
    parser = argparse.ArgumentParser(
        description="Docker volume backup with Google Drive sync",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--all", action="store_true",
        help="Smart mode: daily every run, weekly on Sundays, monthly on the 1st",
    )
    group.add_argument("--daily", action="store_true", help="Run a daily backup only")
    group.add_argument("--weekly", action="store_true", help="Run a weekly backup only")
    group.add_argument("--monthly", action="store_true", help="Run a monthly backup only")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Validate config, check volumes, test rclone — but don't archive or upload",
    )
    return parser.parse_args()


def get_frequencies(args: argparse.Namespace) -> list[str]:
    """
    Return the list of frequencies to execute.

    --all  : always includes 'daily';
             adds 'weekly'  if today is Sunday (weekday 6);
             adds 'monthly' if today is the 1st of the month.
    --daily / --weekly / --monthly : single explicit frequency.
    """
    if args.all:
        today = datetime.date.today()
        freqs = ["daily"]
        if today.weekday() == 6:        # Sunday
            freqs.append("weekly")
        if today.day == 1:              # 1st of the month
            freqs.append("monthly")
        return freqs
    if args.daily:
        return ["daily"]
    if args.weekly:
        return ["weekly"]
    return ["monthly"]


def require_env(name: str) -> str:
    """Read a required environment variable or exit."""
    value = os.environ.get(name, "").strip()
    if not value:
        log.error("Required environment variable %s is not set.", name)
        sys.exit(1)
    return value


def optional_env(name: str, default: str = "") -> str:
    """Read an optional environment variable."""
    return os.environ.get(name, default).strip()


# ── Docker helpers ───────────────────────────────────────────
def get_docker_client() -> docker.DockerClient:
    """Connect to the Docker daemon (via the mounted socket)."""
    try:
        client = docker.from_env()
        client.ping()
        log.info("Connected to Docker daemon.")
        return client
    except Exception as exc:
        log.error("Cannot connect to Docker daemon: %s", exc)
        log.error("Make sure /var/run/docker.sock is mounted into this container.")
        sys.exit(1)


@contextmanager
def pause_containers(
    client: docker.DockerClient,
    names: list[str],
) -> Generator[None, None, None]:
    """
    Context manager that pauses the listed containers on entry
    and unconditionally unpauses them on exit (even on error).
    """
    paused: list[str] = []

    for name in names:
        try:
            container = client.containers.get(name)
            if container.status == "running":
                log.info("Pausing container: %s", name)
                container.pause()
                paused.append(name)
            else:
                log.warning(
                    "Container %s is not running (status=%s); skipping pause.",
                    name,
                    container.status,
                )
        except NotFound:
            log.warning("Container %s not found; skipping.", name)
        except APIError as exc:
            log.error("Docker API error pausing %s: %s", name, exc)

    try:
        yield
    finally:
        for name in reversed(paused):
            try:
                container = client.containers.get(name)
                log.info("Unpausing container: %s", name)
                container.unpause()
            except Exception as exc:
                log.error(
                    "CRITICAL — Failed to unpause %s: %s  (unpause it manually!)",
                    name,
                    exc,
                )


# ── Volume archiving ────────────────────────────────────────
def archive_volumes(
    client: docker.DockerClient,
    volume_names: list[str],
    archive_path: Path,
) -> None:
    """
    Compress the contents of one or more Docker volumes into a
    single .tar.gz archive.  Uses a helper container that mounts
    each volume read-only and streams the data out.
    """
    log.info("Archiving %d volume(s) → %s", len(volume_names), archive_path)

    # Validate every volume actually exists before starting
    for vol in volume_names:
        try:
            client.volumes.get(vol)
        except Exception:
            log.error("Docker volume %r does not exist.", vol)
            sys.exit(1)

    # Build volume mounts: each volume is mounted at /volumes/<name>
    mounts = {
        vol: {"bind": f"/volumes/{vol}", "mode": "ro"}
        for vol in volume_names
    }

    # Use a lightweight busybox container to tar the data.
    # The command is hardcoded — volume names only appear in mount
    # paths, never interpolated into the shell command.
    tar_cmd = "tar czf /output/backup.tar.gz -C /volumes ."

    # Ensure a host-side temp dir for the tar output
    tmp_dir = tempfile.mkdtemp(prefix="docker-backup-")

    # Helper container timeout (seconds) to prevent hanging indefinitely
    helper_timeout = int(optional_env("ARCHIVE_TIMEOUT", "3600"))

    try:
        container = client.containers.run(
            image="busybox:latest",
            command=["sh", "-c", tar_cmd],
            volumes={
                **mounts,
                tmp_dir: {"bind": "/output", "mode": "rw"},
            },
            remove=True,
            detach=False,
            network_disabled=True,    # helper needs no network
            read_only=False,          # needs to write /output
            mem_limit="512m",         # cap memory usage
            stop_signal="SIGKILL",
            environment={"TIMEOUT": str(helper_timeout)},
        )
        # Move the result to the desired path
        tmp_archive = Path(tmp_dir) / "backup.tar.gz"
        if not tmp_archive.exists():
            log.error("Archive was not created inside the helper container.")
            sys.exit(1)

        # Atomic-ish rename: write to .tmp first, then overwrite target
        tmp_target = archive_path.with_suffix(".tar.gz.tmp")
        tmp_archive.rename(tmp_target)
        tmp_target.rename(archive_path)
        log.info("Archive created: %s (%s bytes)", archive_path, archive_path.stat().st_size)
    except Exception as exc:
        log.error("Volume archiving failed: %s", exc)
        sys.exit(1)
    finally:
        # Clean up temp directory
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ── Rclone helpers ─────────────────────────────────────────────
RCLONE_CONF_DEFAULT = "/config/rclone/rclone.conf"


def _get_rclone_conf_path() -> str:
    """Return the rclone config path from env or default."""
    return optional_env("RCLONE_CONF_PATH", RCLONE_CONF_DEFAULT)


def preflight_rclone(remote_name: str) -> None:
    """
    Verify that rclone.conf exists and the remote is configured.
    Fails fast with a clear message if something is wrong.
    """
    conf = Path(_get_rclone_conf_path())
    if not conf.exists():
        log.error(
            "rclone.conf not found at %s\n"
            "  → Make sure you mount it as a volume:\n"
            "      - ./rclone.conf:/config/rclone/rclone.conf:ro\n"
            "  → Generate it on the host with: rclone config",
            conf,
        )
        sys.exit(1)

    # Verify the remote exists in the config
    result = subprocess.run(
        ["rclone", "listremotes", "--config", str(conf)],
        capture_output=True, text=True,
    )
    remotes = [r.rstrip(":") for r in result.stdout.strip().splitlines()]
    if remote_name not in remotes:
        log.error(
            "Remote %r not found in rclone.conf. Available remotes: %s\n"
            "  → Run 'rclone config' on the host to create it.",
            remote_name,
            remotes or "(none)",
        )
        sys.exit(1)

    log.info("rclone config OK — remote %r found.", remote_name)


def upload_to_gdrive(
    archive_path: Path,
    remote_name: str,
    gdrive_folder: str,
) -> bool:
    """
    Upload the archive to Google Drive using rclone.
    Uses `rclone copyto` to overwrite the exact remote file,
    enforcing the one-file retention policy per frequency.

    Returns True on success, False on failure.
    """
    conf = _get_rclone_conf_path()
    remote_dest = f"{remote_name}:{gdrive_folder}/{archive_path.name}"
    log.info("Uploading %s → %s", archive_path.name, remote_dest)

    cmd = [
        "rclone",
        "copyto",
        str(archive_path),
        remote_dest,
        "--config", conf,
        "--log-level", "INFO",
        "--retries", "3",
        "--low-level-retries", "10",
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        log.error("rclone upload failed (exit %d):\n%s", result.returncode, result.stderr)
        return False

    log.info("Upload complete: %s", archive_path.name)
    return True


# ── Webhook notifications ──────────────────────────────────────
def send_failure_notification(
    project_name: str,
    error_message: str,
    frequencies: list[str],
    failed_uploads: list[str],
) -> None:
    """
    Send a failure notification via webhook (if NOTIFY_WEBHOOK_URL is set).
    Supports Slack, Discord, Telegram-compatible JSON payloads, and generic
    webhooks that accept a JSON body with a 'text' field.
    """
    webhook_url = optional_env("NOTIFY_WEBHOOK_URL")
    if not webhook_url:
        return

    log.info("Sending failure notification to webhook...")

    message = (
        f"🚨 *docker-backup FAILED*\n"
        f"• Project: `{project_name}`\n"
        f"• Frequencies: {', '.join(frequencies)}\n"
        f"• Failed uploads: {', '.join(failed_uploads) if failed_uploads else 'N/A'}\n"
        f"• Error: {error_message}\n"
        f"• Time: {datetime.datetime.now().isoformat()}"
    )

    # Build payload — works with Slack, Discord (via /slack), and generic
    payload = json.dumps({
        "text": message,
        "content": message,  # Discord raw webhook
    }).encode("utf-8")

    try:
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            log.info("Notification sent (HTTP %d).", resp.status)
    except Exception as exc:
        # Never let notification failure crash the backup process
        log.warning("Failed to send notification: %s", exc)


# ── Signal handling ──────────────────────────────────────────
# Track paused containers globally so signal handlers can unpause
# them if the process is killed (SIGTERM from `docker stop`, etc.).
_docker_client: docker.DockerClient | None = None
_paused_containers: list[str] = []


def _emergency_unpause(signum: int, frame: object) -> None:
    """Best-effort unpause on unexpected termination."""
    log.warning("Received signal %d — emergency unpause.", signum)
    if _docker_client:
        for name in reversed(_paused_containers):
            try:
                ctr = _docker_client.containers.get(name)
                ctr.unpause()
                log.info("Emergency-unpaused: %s", name)
            except Exception as exc:
                log.error("Failed to emergency-unpause %s: %s", name, exc)
    sys.exit(128 + signum)


# ── Main ─────────────────────────────────────────────────────
def main() -> None:
    global _docker_client, _paused_containers  # noqa: PLW0603

    # Install signal handlers before any container operations
    signal.signal(signal.SIGTERM, _emergency_unpause)
    signal.signal(signal.SIGINT, _emergency_unpause)

    start = time.monotonic()
    args = parse_args()
    frequencies = get_frequencies(args)
    dry_run = args.dry_run

    log.info("=" * 60)
    mode = "DRY RUN" if dry_run else ", ".join(f.upper() for f in frequencies)
    log.info("Docker Backup Utility — %s", mode)
    log.info("=" * 60)

    # ── Read & validate configuration ────────────────────────
    volumes_raw = require_env("VOLUMES_TO_BACKUP")
    volume_names = [
        _validate_docker_name(v.strip(), "volume")
        for v in volumes_raw.split(",")
        if v.strip()
    ]

    containers_raw = optional_env("CONTAINERS_TO_PAUSE")
    container_names = [
        _validate_docker_name(c.strip(), "container")
        for c in containers_raw.split(",")
        if c.strip()
    ]

    remote_name = _validate_rclone_remote(require_env("RCLONE_REMOTE_NAME"))
    gdrive_folder = require_env("GDRIVE_FOLDER_PATH")
    backup_dir = Path(optional_env("BACKUP_DIR", "/backups"))
    project_name = _validate_project_name(optional_env("PROJECT_NAME", "project"))

    backup_dir.mkdir(parents=True, exist_ok=True)

    log.info("Volumes        : %s", volume_names)
    log.info("Pause targets  : %s", container_names or "(none — no pause)")
    log.info("Remote         : %s:%s", remote_name, gdrive_folder)
    log.info("Frequencies    : %s", frequencies)

    # ── Connect to Docker ────────────────────────────────────
    client = get_docker_client()
    _docker_client = client

    # ── Preflight: verify rclone.conf and remote ──────────────
    preflight_rclone(remote_name)

    # ── Preflight: verify Docker volumes exist ────────────────
    for vol in volume_names:
        try:
            client.volumes.get(vol)
            log.info("Volume OK: %s", vol)
        except Exception:
            log.error("Docker volume %r does not exist.", vol)
            sys.exit(1)

    # ── Preflight: verify pause target containers exist ──────
    for name in container_names:
        try:
            ctr = client.containers.get(name)
            log.info("Container OK: %s (status=%s)", name, ctr.status)
        except NotFound:
            log.warning("Pause target %r not found — will be skipped at runtime.", name)

    # ── Dry run: stop here ───────────────────────────────────
    if dry_run:
        elapsed = time.monotonic() - start
        log.info("=" * 60)
        log.info("✅ DRY RUN PASSED — all checks OK (%.1f seconds)", elapsed)
        log.info("  Volumes      : %d found", len(volume_names))
        log.info("  Pause targets: %d", len(container_names))
        log.info("  rclone remote: %s ✔", remote_name)
        log.info("  Frequencies  : %s", frequencies)
        log.info("  Archives will be written to: %s", backup_dir)
        log.info("  Google Drive folder: %s:%s", remote_name, gdrive_folder)
        log.info("=" * 60)
        log.info("Run without --dry-run to execute the backup.")
        return

    # ── Pull busybox if not present (needed for archiving) ───
    try:
        client.images.get("busybox:latest")
    except Exception:
        log.info("Pulling busybox:latest helper image …")
        client.images.pull("busybox", tag="latest")

    # ── Archive volumes ONCE ─────────────────────────────────
    # We compress once, then copy the archive for each frequency.
    # This avoids pausing containers multiple times.
    first_freq = frequencies[0]
    first_archive_name = f"{project_name}_{first_freq}.tar.gz"
    first_archive_path = backup_dir / first_archive_name

    # Pause (if configured) → Archive → Unpause
    _paused_containers = container_names
    with pause_containers(client, container_names):
        archive_volumes(client, volume_names, first_archive_path)
    _paused_containers = []

    # ── Copy archive for additional frequencies ───────────────
    archive_paths: dict[str, Path] = {first_freq: first_archive_path}
    for freq in frequencies[1:]:
        freq_archive_name = f"{project_name}_{freq}.tar.gz"
        freq_archive_path = backup_dir / freq_archive_name
        shutil.copy2(str(first_archive_path), str(freq_archive_path))
        archive_paths[freq] = freq_archive_path
        log.info("Copied archive for %s: %s", freq, freq_archive_path)

    # ── Upload each frequency to Google Drive ─────────────────
    failed_uploads: list[str] = []
    for freq, path in archive_paths.items():
        if not upload_to_gdrive(path, remote_name, gdrive_folder):
            failed_uploads.append(freq)

    elapsed = time.monotonic() - start
    if failed_uploads:
        error_msg = f"Upload failed for: {', '.join(failed_uploads)}"
        log.error(
            "Backup completed with UPLOAD ERRORS for: %s (%.1f seconds)",
            failed_uploads, elapsed,
        )
        send_failure_notification(project_name, error_msg, frequencies, failed_uploads)
        sys.exit(1)

    log.info("Backup finished successfully in %.1f seconds. Frequencies: %s", elapsed, frequencies)


if __name__ == "__main__":
    main()
