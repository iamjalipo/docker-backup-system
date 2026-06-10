<div align="center">

# 🐳 docker-backup

**Containerized Docker volume backups with Google Drive sync**

[![Docker](https://img.shields.io/badge/Docker-20.10+-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![rclone](https://img.shields.io/badge/rclone-latest-F6A81C?logo=rclone&logoColor=white)](https://rclone.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

A **reusable, drop-in backup container** that compresses Docker volumes, safely pauses databases during archiving, and uploads to Google Drive — all with a strict **one-file-per-frequency** retention policy so your cloud storage never bloats.

[Quick Start](#-quick-start) · [Configuration](#%EF%B8%8F-configuration) · [Multi-Project](#%EF%B8%8F-multi-project-server-nginx-proxy-setup) · [Automation](#-automation-with-cron) · [Security](#-security) · [Guide](guide.md)

</div>

---

## ✨ Features

- 📦 **Volume archiving** — Compresses any Docker volume into `.tar.gz` archives
- ☁️ **Google Drive sync** — Uploads via `rclone` with automatic overwrite retention
- 🔄 **`--all` mode** — One cron job handles daily + weekly (Sundays) + monthly (1st) automatically
- 🚀 **Zero downtime by default** — No container pausing unless you explicitly opt in
- ⏸️ **Optional DB freeze** — Pause containers only when needed (raw DB file consistency)
- 🔔 **Webhook notifications** — Get Slack/Discord/Telegram alerts if an upload fails
- 🧪 **Dry-run mode** — Test your configuration safely without archiving or uploading
- 🛡️ **Fail-fast preflight** — Verifies `rclone.conf` and volumes exist before starting
- 🔒 **Security hardened** — Non-root user, input validation, signal-safe unpause
- 🧩 **Drop-in integration** — Add to any project via Docker Compose
- 💾 **Atomic writes** — Archives write to `.tmp` first, then rename (no partial files)

---

## 📐 Architecture

```
┌──────────────────────────────────────────────────────┐
│  Host Machine                                        │
│                                                      │
│   ┌─────────────┐   docker.sock     ┌─────────────┐  │
│   │  App / DB   │   (read volumes)  │   Backup    │  │
│   │  Containers │──────────────────►│  Container  │  │
│   └──────┬──────┘   (no downtime)  └──────┬──────┘  │
│          │                                │          │
│    Docker Volumes                  rclone copyto     │
│    (source data)                         │          │
│                                          ▼          │
│                                   Google Drive      │
│                                   (1 file/freq)     │
└──────────────────────────────────────────────────────┘
```

**Per backup run:**  Read volumes → Compress to `.tar.gz` → Upload to Google Drive (zero downtime)

---

## 📂 Project Structure

```
docker-backup/
├── Dockerfile           # Backup image (Python 3.11 + rclone + Docker SDK)
├── backup.py            # Core backup logic
├── requirements.txt     # Python dependencies
├── docker-compose.yml   # Template — works for 1 or N projects
├── .dockerignore        # Prevents secrets leaking into image layers
├── .gitignore           # Excludes rclone.conf and build artifacts
├── guide.md             # Detailed setup guide
├── LICENSE              # MIT License
└── README.md            # This file
```

---

## 🚀 Quick Start

### 1. Authenticate with Google Drive (one-time)

Install [rclone](https://rclone.org/install/) on your **host machine**, then:

```bash
rclone config
```

Follow the prompts to create a remote named `gdrive` (or any name):

```
n) New remote
name> gdrive
Storage> drive
scope> 1          # Full access
Use auto config? y
```

Copy the generated config into your project:

```bash
cp ~/.config/rclone/rclone.conf ./rclone.conf
```

### 2. Edit `docker-compose.yml`

Open `docker-compose.yml` and update the `backup-myproject` service with your volume names, container names, and Google Drive folder. Uncomment additional service blocks for more projects.

### 3. Build & run

```bash
docker compose build
docker compose run --rm backup-myproject --all
```

`--all` creates a daily backup every run, plus weekly on Sundays and monthly on the 1st — with **zero downtime**.

---

## ⚙️ Configuration

### Environment Variables

| Variable | Required | Default | Description |
|---|:---:|---|---|
| `VOLUMES_TO_BACKUP` | ✅ | — | Comma-separated Docker volume names |
| `CONTAINERS_TO_PAUSE` | ❌ | `""` | Comma-separated container names to freeze |
| `RCLONE_REMOTE_NAME` | ✅ | — | Name of the rclone remote (e.g. `gdrive`) |
| `GDRIVE_FOLDER_PATH` | ✅ | — | Target folder path inside Google Drive |
| `PROJECT_NAME` | ❌ | `project` | Prefix for archive filenames |
| `NOTIFY_WEBHOOK_URL` | ❌ | `""` | Webhook URL for failure alerts (Slack/Discord/etc) |
| `BACKUP_DIR` | ❌ | `/backups` | Local archive storage inside container |
| `ARCHIVE_TIMEOUT` | ❌ | `3600` | Max seconds for the archive helper container |

### Frequency Flags

| Flag | Behavior | Archives Created |
|---|---|---|
| `--all` | **(Recommended)** daily every run, + weekly on Sundays, + monthly on 1st | 1–3 per run |
| `--daily` | Daily backup only | 1 |
| `--weekly` | Weekly backup only | 1 |
| `--monthly` | Monthly backup only | 1 |
| `--dry-run` | **(Modifier)** Validate config and check connections without doing work | 0 |

> 💡 With `--all`, you only need **one cron job per project**. The script automatically decides which frequencies to create based on the current date.

### Volume Mounts

| Mount | Purpose |
|---|---|
| `/var/run/docker.sock` | Access to host Docker daemon (read-only) |
| `/config/rclone/rclone.conf` | rclone authentication config (read-only) |
| `/backups` | Persistent local backup storage (optional) |

---

## 🖥️ Multi-Project Server (Nginx Proxy Setup)

The `docker-compose.yml` is designed to scale from **1 project to many**. For servers running multiple projects behind a shared nginx reverse proxy, simply uncomment and duplicate the service blocks:

```
Server
├── nginx-proxy/          ← global reverse proxy (nginx-proxy, Traefik, etc.)
├── project-alpha/        ← site A with its own docker-compose
├── project-beta/         ← site B with its own docker-compose
├── project-gamma/        ← site C with its own docker-compose
└── docker-backup/        ← THIS — one backup utility for all projects
    ├── docker-compose.yml
    └── rclone.conf
```

### Why this works

The backup container accesses the host's Docker daemon via `docker.sock`, which means it can see **every volume and container on the host**, regardless of which Compose project they belong to. Each project gets its own backup service with isolated config. YAML anchors (`x-backup-base`) eliminate config duplication.

### Google Drive folder structure

```
Google Drive
└── Backups/
    └── server01/
        ├── alpha/
        │   ├── alpha_daily.tar.gz
        │   ├── alpha_weekly.tar.gz
        │   └── alpha_monthly.tar.gz
        ├── beta/
        │   ├── beta_daily.tar.gz
        │   └── ...
        ├── gamma/
        │   └── ...
        └── nginx/
            └── nginx_weekly.tar.gz
```

### Run individual backups

```bash
cd /path/to/docker-backup

# Back up a specific project
docker compose run --rm backup-alpha --all
docker compose run --rm backup-beta  --all
docker compose run --rm backup-gamma --all
```

### Find your volume names

```bash
# List all Docker volumes on the host
docker volume ls

# Typical output:
# DRIVER    VOLUME NAME
# local     project-alpha_db_data
# local     project-alpha_media
# local     project-beta_db_data
# local     project-beta_wp_content
# local     project-gamma_mongo_data
# local     nginx-proxy_conf
# local     nginx-proxy_certs
```

### Cron for multi-project servers

With `--all`, you only need **one cron job per project** — the script figures out which frequencies apply:

```cron
BACKUP_DIR=/path/to/docker-backup

# Every day at 03:00 AM (stagger by 10 min per project)
0  3 * * *   cd $BACKUP_DIR && docker compose run --rm backup-alpha --all  >> /var/log/backup.log 2>&1
10 3 * * *   cd $BACKUP_DIR && docker compose run --rm backup-beta  --all  >> /var/log/backup.log 2>&1
20 3 * * *   cd $BACKUP_DIR && docker compose run --rm backup-gamma --all  >> /var/log/backup.log 2>&1
30 3 * * *   cd $BACKUP_DIR && docker compose run --rm backup-nginx --all  >> /var/log/backup.log 2>&1
```

**What happens automatically:**
- **Every day** → creates `{project}_daily.tar.gz`
- **Sundays** → also creates `{project}_weekly.tar.gz`
- **1st of month** → also creates `{project}_monthly.tar.gz`

Each file **replaces** the previous one on Google Drive — no accumulation, no cleanup.

> **Note:** Use the **full Docker volume name** as shown by `docker volume ls`. Compose prefixes them with the project directory (e.g., `myapp_db_data`).

---

## ⏰ Automation with Cron

For single-project setups, edit your host's crontab (`crontab -e`):

```cron
# Every day at 03:00 AM — --all handles daily/weekly/monthly automatically
0 3 * * *   cd /path/to/docker-backup && docker compose run --rm backup-myproject --all >> /var/log/backup.log 2>&1
```

**That's it — one line.** The `--all` flag creates daily every run, adds weekly on Sundays, and monthly on the 1st.

**Windows users:** Use Task Scheduler — create a Basic Task with trigger set to daily and action: `docker compose run --rm backup-myproject --all` in your project directory.

---

## 🔄 Retention Policy

The retention model is **simple and predictable** — at any given time, your Google Drive holds exactly **3 files**:

| Frequency | Google Drive File | Behavior |
|---|---|---|
| Daily | `{project}_daily.tar.gz` | Overwritten every run |
| Weekly | `{project}_weekly.tar.gz` | Overwritten every run |
| Monthly | `{project}_monthly.tar.gz` | Overwritten every run |

- `rclone copyto` replaces the target file in-place — **no accumulation, no cleanup needed**
- Google Drive's built-in version history (30 days free / 100 versions on Workspace) provides implicit granularity

---

## 🔒 Security

This project follows container security best practices:

| Measure | Details |
|---|---|
| **Non-root container** | Runs as a dedicated `backup` user, not root |
| **Input validation** | All env var inputs are validated against strict regex patterns |
| **Signal-safe unpause** | `SIGTERM`/`SIGINT` handlers guarantee containers are unpaused |
| **Read-only mounts** | `docker.sock` and `rclone.conf` mounted as `:ro` |
| **no-new-privileges** | Container cannot escalate privileges via `setuid`/`setgid` |
| **Network-disabled helper** | The busybox archiver runs with networking disabled |
| **Memory-capped helper** | busybox container limited to 512 MB |
| **.dockerignore** | Prevents `rclone.conf` from leaking into image layers |
| **Atomic writes** | Archives use `.tmp` → rename to prevent partial file corruption |
| **Volume validation** | Verifies Docker volumes exist before attempting archival |

### ⚠️ Important Security Notes

- **Never commit `rclone.conf`** — it contains OAuth tokens. The `.gitignore` already excludes it.
- **`docker.sock` access is powerful** — any container with socket access can control Docker. Mount as read-only and use only in trusted environments.
- For sensitive data, consider adding GPG encryption before upload.
- Consider using a **dedicated Google service account** instead of personal OAuth tokens in production.

---

## 🐛 Troubleshooting

<details>
<summary><b>rclone.conf not found or Remote not found</b></summary>

The preflight check ensures your configuration is valid before starting.
- Ensure `rclone.conf` is mounted: `- ./rclone.conf:/config/rclone/rclone.conf:ro`
- Ensure the `RCLONE_REMOTE_NAME` exactly matches the `[section]` in the file.
</details>

<details>
<summary><b>Cannot connect to Docker daemon</b></summary>

Ensure the Docker socket is mounted:
```yaml
volumes:
  - /var/run/docker.sock:/var/run/docker.sock:ro
```

On some systems, you may need to match the Docker group GID:
```bash
# Check your host's docker GID
getent group docker

# Pass it as a build arg
docker compose build --build-arg DOCKER_GID=<your-gid> backup
```
</details>

<details>
<summary><b>rclone authentication expired</b></summary>

OAuth tokens can expire after ~90 days of inactivity. Refresh them:
```bash
rclone config reconnect gdrive:
cp ~/.config/rclone/rclone.conf ./rclone.conf
```
</details>

<details>
<summary><b>Container stuck in paused state</b></summary>

If the backup process was killed with `SIGKILL`, the signal handler can't run:
```bash
docker ps --filter "status=paused"
docker unpause <container_name>
```
</details>

<details>
<summary><b>Permission denied errors</b></summary>

The non-root `backup` user needs read access to `docker.sock`. Ensure the `DOCKER_GID` build arg matches your host:
```bash
stat -c '%g' /var/run/docker.sock   # Get the GID
docker compose build --build-arg DOCKER_GID=<gid> backup
```
</details>


---

## 📄 License

This project is licensed under the [MIT License](LICENSE).

---

<div align="center">

**Built with ❤️ using Python, Docker SDK, and rclone**

</div>
