# 📘 Complete Setup Guide

This guide will walk you through setting up `docker-backup` from scratch, step-by-step. By the end, you will have a fully functional, automated backup system syncing to your Google Drive.

---

## Step 1: Create a Google Drive Folder
Before starting, go to your Google Drive and create the folder where you want your backups to live. 
For example: `Backups/myproject`

---

## Step 2: Authenticate with Google Drive (rclone)
The backup container needs permission to upload files to your Google Drive. We will use `rclone` on your host machine to generate a configuration file with an OAuth token.

**1. Install rclone on your host machine:**
```bash
# On Linux/macOS
curl https://rclone.org/install.sh | sudo bash
```
*(For Windows, download the executable from the [rclone website](https://rclone.org/downloads/))*

**2. Start the interactive config:**
```bash
rclone config
```

**3. Follow the prompts exactly:**
```text
No remotes found, make a new one?
n) New remote
name> gdrive                      <-- This is your RCLONE_REMOTE_NAME

Type of storage to configure.
Storage> drive                    <-- Type "drive" for Google Drive

Google Application Client Id
client_id>                        <-- Leave blank and press Enter

Google Application Client Secret
client_secret>                    <-- Leave blank and press Enter

Scope that rclone should use when requesting access from drive.
scope> 1                          <-- Type "1" for Full Access

Service Account Credentials JSON file path
service_account_file>             <-- Leave blank and press Enter

Edit advanced config?
y/n> n                            <-- Type "n"

Use auto config?
 * Say Y if not sure
 * Say N if you are working on a remote or headless machine
y/n> y                            <-- Type "y" (or "n" if on a headless server, and follow the link it gives you)
```

**4. Authorize in your browser:**
Your browser will open. Log into your Google Account and click **Allow**.

**5. Finish setup:**
```text
Configure this as a Shared Drive (Team Drive)?
y/n> n                            <-- Type "n"
```

**6. Copy the config to your project:**
```bash
# Copy the generated config into the docker-backup directory
cp ~/.config/rclone/rclone.conf /path/to/docker-backup/rclone.conf
```

---

## Step 3: Find your Docker Group ID (GID)
For security, the backup container runs as a non-root user. To allow this user to access the Docker daemon, it needs to be in the same group as the host's `docker.sock`.

Run this command on your host:
```bash
getent group docker
```
*Output example: `docker:x:999:jalipo`*

Take note of the number (`999` in this case). This is your **DOCKER_GID**.

---

## Step 4: Configure `docker-compose.yml`

1. Open the `docker-compose.yml` file.
2. Find the `DOCKER_GID` build argument and set it to the number you found in Step 3.
   ```yaml
       args:
         DOCKER_GID: "999"
   ```
3. Update the `VOLUMES_TO_BACKUP` variable. Run `docker volume ls` to find the exact names of your Docker volumes.
   ```yaml
       environment:
         VOLUMES_TO_BACKUP: "myproject_db_data"
   ```
4. Set the `GDRIVE_FOLDER_PATH` to the folder you created in Step 1.
   ```yaml
         GDRIVE_FOLDER_PATH: "Backups/myproject"
   ```
5. *(Optional)* If you set up a webhook URL (like Slack or Discord), uncomment `NOTIFY_WEBHOOK_URL` and add your link.

---

## Step 5: Test the Configuration (Dry Run)

Before creating any archives or uploading data, test your setup with a Dry Run. This will verify that your volumes exist, your `rclone.conf` is valid, and the remote exists.

```bash
docker compose build
docker compose run --rm backup-myproject --all --dry-run
```

**Expected output:**
```text
============================================================
✅ DRY RUN PASSED — all checks OK
  Volumes      : 1 found
  Pause targets: 0
  rclone remote: gdrive ✔
  Frequencies  : ['daily']
  Archives will be written to: /backups
  Google Drive folder: gdrive:Backups/myproject
============================================================
```

---

## Step 6: Run Your First Backup

If the dry run passed successfully, run the actual backup:

```bash
docker compose run --rm backup-myproject --all
```

Check your Google Drive! You should see the new `.tar.gz` archive in your folder.

---

## Step 7: Automate with Cron

You don't want to run this manually. Set up a cron job to run it automatically.

1. Open your crontab:
   ```bash
   crontab -e
   ```
2. Add this line to run the backup every day at 3:00 AM:
   ```cron
   # docker-backup — handles daily, weekly (Sundays), and monthly (1st) automatically
   0 3 * * *   cd /path/to/docker-backup && docker compose run --rm backup-myproject --all >> /var/log/docker-backup.log 2>&1
   ```

**You're done!** 🎉 Your Docker volumes are now safely backed up to Google Drive with automated retention and zero downtime.
