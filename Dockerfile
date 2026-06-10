# ============================================================
# Docker Backup Utility
# Python 3.11-slim + rclone + Docker SDK
# ============================================================
FROM python:3.11-slim

LABEL maintainer="docker-backup-utility"
LABEL description="Containerized backup utility with Google Drive sync via rclone"

# ── System dependencies ──────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        unzip \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# ── Install rclone (latest stable) ───────────────────────────
# Using the official install script — pinned installs can be done
# by downloading a specific version from https://downloads.rclone.org/
RUN curl -fsSL https://rclone.org/install.sh | bash \
    && rclone version

# ── Python dependencies ──────────────────────────────────────
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# ── Application code ─────────────────────────────────────────
COPY backup.py /app/backup.py

WORKDIR /app

# ── Create non-root user & directories ───────────────────────
# The container needs access to docker.sock (owned by root:docker
# on the host). We add the backup user to the "docker" group (GID
# 999 on most systems). If your host uses a different GID, override
# with --build-arg DOCKER_GID=<your-gid>.
ARG DOCKER_GID=999
RUN groupadd -g ${DOCKER_GID} dockerhost || true \
    && useradd -r -s /usr/sbin/nologin -G dockerhost backup \
    && mkdir -p /backups /config/rclone \
    && chown -R backup:backup /backups /config/rclone /app

USER backup

ENTRYPOINT ["python", "/app/backup.py"]
