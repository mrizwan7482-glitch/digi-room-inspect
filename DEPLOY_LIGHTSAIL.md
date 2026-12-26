# Home2 · Digi Room Inspect — AWS Lightsail Production Deployment Guide

Production deployment guide for **AWS Lightsail (Mumbai `ap-south-1`, 2 GB RAM / 2 vCPU / 60 GB SSD, Ubuntu 24.04 LTS)** using Docker Compose (`infra/compose.prod.yaml`), local SSD storage, 60-day raw photo retention, permanent PDF archive, and Let's Encrypt HTTPS for `digiroominspect.duckdns.org`.

---

## 1. Server Prerequisites & Existing Infrastructure

Target production environment:

| Setting | Value |
|---|---|
| Region / Plan | Mumbai (`ap-south-1`) · 2 GB RAM / 2 vCPU / 60 GB SSD |
| OS | Ubuntu 24.04 LTS |
| Static IPv4 | `3.6.13.240` |
| Domain | `digiroominspect.duckdns.org` |
| Lightsail Firewall | Ports `22` (SSH), `80` (HTTP), `443` (HTTPS) only |
| Host Firewall | `ufw` enabled (`22`, `80`, `443` allowed) |
| Existing TLS Cert | `/etc/letsencrypt/live/digiroominspect.duckdns.org/{fullchain,privkey}.pem` |

Verify DNS, firewall, and existing certificate before starting:

```bash
dig +short digiroominspect.duckdns.org   # Should return 3.6.13.240
sudo ufw status verbose
sudo certbot certificates
```

Keep PostgreSQL (`5432`) and FastAPI (`8000`) closed in both Lightsail Firewall and UFW. Enable **Lightsail Automatic Snapshots** in the AWS Lightsail Console for daily full-disk backups.

---

## 2. Configure 2 GB Swap (for 2 GB RAM Server)

Check if swap is already enabled; if empty, create a 2 GB swap file on the 60 GB SSD to prevent OOM during Docker builds and Chromium PDF rendering:

```bash
swapon --show
free -h

# Run only if no swap is active yet:
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-swap.conf
sudo sysctl -p /etc/sysctl.d/99-swap.conf
free -h
```

---

## 3. Install Docker Engine & Compose v2

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y git curl ca-certificates

curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker

docker --version && docker compose version
```

---

## 4. Clone Repository from `main`

```bash
sudo mkdir -p /opt/digi-room-inspect
sudo chown "$USER":"$USER" /opt/digi-room-inspect
git clone -b main https://github.com/mrizwan7482-glitch/digi-room-inspect.git /opt/digi-room-inspect
cd /opt/digi-room-inspect
```

---

## 5. Configure Production Environment (`.env.prod`)

`.env.prod` is excluded from Git via `.gitignore`. Never commit real secrets or passwords.

```bash
cd /opt/digi-room-inspect
cp .env.prod.example .env.prod
chmod 600 .env.prod

# Generate a strong PostgreSQL password
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Edit `.env.prod` (`nano .env.prod`) and verify every value:

```env
APP_ENV=production
DOMAIN=digiroominspect.duckdns.org
PUBLIC_BASE_URL=https://digiroominspect.duckdns.org
COOKIE_SECURE=true
TRUSTED_ORIGINS=https://digiroominspect.duckdns.org

POSTGRES_DB=digi_room_inspect
POSTGRES_USER=dri_app
POSTGRES_PASSWORD=<PASTE_GENERATED_PASSWORD>
DB_HOST=db
DB_PORT=5432

DEFAULT_TIMEZONE=Asia/Kolkata
DEFAULT_REPORT_SEND_TIME=00:05

# Private local SSD storage (shared Docker volume between api and worker)
STORAGE_BACKEND=local
LOCAL_STORAGE_ROOT=/var/lib/digi-room-inspect/private

S3_BUCKET=
S3_ENDPOINT_URL=
S3_REGION=
S3_ACCESS_KEY_ID=
S3_SECRET_ACCESS_KEY=

# SMTP (e.g. Gmail SMTP with Google App Password)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USERNAME=your-email@gmail.com
SMTP_PASSWORD=your-16-char-app-password
SMTP_FROM=your-email@gmail.com

MAX_PDF_ATTACHMENT_BYTES=8388608
SESSION_ABSOLUTE_HOURS=168
SESSION_IDLE_MINUTES=10080
PHOTO_RETENTION_DAYS=60
```

> **Notes:**
> - `PHOTO_RETENTION_DAYS=60` keeps raw inspection JPEGs for 60 days and deletes them once archived in a `READY` daily PDF (and accepted via email if enabled).
> - Generated PDFs are archived permanently in the `storage_data` volume.

---

## 6. Build Images & Safely Transition from Host Nginx to Docker Nginx

Host Nginx currently occupies ports `80` and `443`, while Docker Compose `web` needs ports `80` and `443`. Build the Docker images **before** stopping host Nginx so transition downtime is only a few seconds, and **do not delete `/etc/letsencrypt`**:

```bash
cd /opt/digi-room-inspect

# 1. Verify existing Let's Encrypt certificate files are intact
sudo ls -la /etc/letsencrypt/live/digiroominspect.duckdns.org/

# 2. Back up host Nginx & Let's Encrypt configs before making changes
sudo tar -czf /root/host-nginx-letsencrypt-backup-$(date +%F).tar.gz /etc/nginx /etc/letsencrypt

# 3. Create the shared ACME webroot directory for Docker Nginx + Certbot renewals
sudo mkdir -p /var/www/certbot
sudo chmod 755 /var/www/certbot

# 4. Validate Compose config and pre-build images while host Nginx is still serving traffic
docker compose --env-file .env.prod -f infra/compose.prod.yaml config >/dev/null && echo "Compose config OK"
docker compose --env-file .env.prod -f infra/compose.prod.yaml build api worker web

# 5. Stop and disable host Nginx right before starting Docker services (do NOT purge /etc/letsencrypt)
sudo systemctl stop nginx
sudo systemctl disable nginx

# 6. Confirm ports 80 and 443 are now free
sudo ss -tulpn | grep -E ':80\b|:443\b' || echo "Ports 80 and 443 are free"
```

---

## 7. Start PostgreSQL

```bash
cd /opt/digi-room-inspect

# Start PostgreSQL 17 and wait until healthy
docker compose --env-file .env.prod -f infra/compose.prod.yaml up -d db
docker compose --env-file .env.prod -f infra/compose.prod.yaml ps
```

---

## 8. Run Alembic Migrations

```bash
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api alembic upgrade head
```

---

## 9. Create Initial Admin Account

```bash
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api python -m app.cli create-admin
```

> **Optional property room seed:** If you create properties with codes `H2SUITES` and `H2RESIDENCY` in the Admin UI first, you can populate their room inventory via:
> ```bash
> docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api python -m app.cli reset-seed-properties --yes
> ```
> *(Do not run `reset-seed-properties` before those properties exist, or on a live database with inspection history you want to keep.)*

---

## 10. Start API, Worker & Docker Nginx Web Services

```bash
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml up -d --build
docker compose --env-file .env.prod -f infra/compose.prod.yaml ps
```

Check that `db`, `api`, `worker`, and `web` are all `Up` (and `db`, `api`, `web` show `healthy`).

---

## 11. Health & Playwright PDF Verification

Verify container health, Nginx syntax, worker heartbeat, and Playwright Chromium PDF generation running as non-root `appuser`:

```bash
cd /opt/digi-room-inspect

# 1. Verify Nginx configuration inside the web container
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T web nginx -t

# 2. Verify backend user & Playwright Chromium PDF rendering inside the worker container
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T worker python -c '
import os, getpass
from app.services.reports import _render_html_to_pdf
pdf = _render_html_to_pdf("<html><body><h1>PDF Smoke Check</h1></body></html>")
assert pdf.startswith(b"%PDF-"), f"Unexpected output: {pdf[:16]!r}"
print("user:", getpass.getuser(), "uid:", os.getuid(), "pdf_bytes:", len(pdf))
'

# 3. Verify worker and API share storage_data
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T api sh -c 'touch /var/lib/digi-room-inspect/private/.write_test'
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T worker sh -c 'test -f /var/lib/digi-room-inspect/private/.write_test && rm /var/lib/digi-room-inspect/private/.write_test && echo "Shared storage OK"'
```

---

## 12. HTTPS, Redirect & Application Verification

```bash
# 1. HTTP -> HTTPS redirect
curl -I -s http://digiroominspect.duckdns.org | grep -iE 'HTTP/|location:'

# 2. API readiness over HTTPS
curl -fsS https://digiroominspect.duckdns.org/api/v1/health/ready

# 3. SPA route over HTTPS
curl -fsS -o /dev/null -w "%{http_code}\n" https://digiroominspect.duckdns.org/login

# 4. Verify internal ports 5432 and 8000 are NOT exposed publicly
sudo ss -tulpn | grep -E ':80\b|:443\b|:5432\b|:8000\b'
```

Browser checks:
1. Open `https://digiroominspect.duckdns.org` in Chrome and sign in with the Admin account.
2. Verify PWA installability (**Install app** in Chrome/Edge or **Add to Home Screen** on mobile).
3. Verify Admin email address in **Users & Audit**, then trigger a test PDF from **Daily reports → Generate daily PDF**.

---

## 13. Automated PostgreSQL Backups (14-Day Retention)

Create `/var/backups/digi-room-inspect` owned by `root:root` (`0700`) and install `/usr/local/bin/dri-pg-backup.sh` without exposing database passwords in CLI arguments or logs:

```bash
sudo mkdir -p /var/backups/digi-room-inspect
sudo chown root:root /var/backups/digi-room-inspect
sudo chmod 700 /var/backups/digi-room-inspect
sudo touch /var/log/dri-pg-backup.log
sudo chmod 640 /var/log/dri-pg-backup.log

sudo tee /usr/local/bin/dri-pg-backup.sh >/dev/null <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="/var/backups/digi-room-inspect"
LOG_FILE="/var/log/dri-pg-backup.log"
STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
DUMP_FILE="${BACKUP_DIR}/dri_$(date +%F).dump"
TMP_FILE="${DUMP_FILE}.tmp"

exec >>"$LOG_FILE" 2>&1
echo "[$STAMP] Starting PostgreSQL backup"

trap 'rm -f "$TMP_FILE"; echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ERROR: PostgreSQL backup failed" >&2' ERR

cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T db \
  sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$TMP_FILE"

if [ ! -s "$TMP_FILE" ]; then
  echo "[$STAMP] ERROR: Backup file is empty"
  exit 1
fi

mv "$TMP_FILE" "$DUMP_FILE"
chmod 600 "$DUMP_FILE"
find "$BACKUP_DIR" -name 'dri_*.dump' -mtime +14 -delete

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Backup completed: $DUMP_FILE ($(du -h "$DUMP_FILE" | cut -f1))"
EOF
sudo chmod 700 /usr/local/bin/dri-pg-backup.sh
```

Schedule the backup in **root's crontab** (`sudo crontab -e`) so it has permission to write to `/var/backups/digi-room-inspect` and `/var/log/dri-pg-backup.log`:

```cron
30 2 * * * /usr/local/bin/dri-pg-backup.sh
```

Verify installation, backup integrity, and restore into a separate temporary database:

```bash
sudo crontab -l
sudo /usr/local/bin/dri-pg-backup.sh
sudo ls -lh /var/backups/digi-room-inspect
sudo tail -n 20 /var/log/dri-pg-backup.log

# Non-destructive restore verification into a temporary database
LATEST_DUMP="$(sudo ls -1t /var/backups/digi-room-inspect/dri_*.dump | head -n 1)"
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T db \
  sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE IF EXISTS dri_restore_test; CREATE DATABASE dri_restore_test;"'
sudo cat "$LATEST_DUMP" | docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T db \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d dri_restore_test --no-owner --no-privileges'
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T db \
  sh -c 'psql -U "$POSTGRES_USER" -d dri_restore_test -c "SELECT version_num FROM alembic_version;"'
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T db \
  sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE IF EXISTS dri_restore_test;"'
```

---

## 14. Automatic SSL Certificate Renewal (Webroot + Docker Nginx)

Because the existing certificate was originally issued with Certbot's `nginx` plugin, clear the `nginx` installer reference and switch its renewal config to `--webroot` (using `/var/www/certbot`, served on port 80 by Docker Nginx), then reload Docker Nginx on deploy — **without reissuing the live certificate**:

```bash
# 1. Inspect renewal config and remove/comment out "installer = nginx" before reconfiguring
sudo cat /etc/letsencrypt/renewal/digiroominspect.duckdns.org.conf
sudo sed -i 's/^installer = nginx/# installer = nginx/' /etc/letsencrypt/renewal/digiroominspect.duckdns.org.conf

# 2. Reconfigure existing cert renewal to use webroot (preserves live cert; tests against staging)
sudo certbot reconfigure --cert-name digiroominspect.duckdns.org --authenticator webroot --webroot-path /var/www/certbot

# 3. Add deploy hook to reload Docker Nginx cleanly (symlinked /etc/letsencrypt is mounted)
sudo mkdir -p /etc/letsencrypt/renewal-hooks/deploy
sudo tee /etc/letsencrypt/renewal-hooks/deploy/reload-dri-web.sh >/dev/null <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T web nginx -s reload
EOF
sudo chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-dri-web.sh

# 4. Verify automatic renewal dry-run & timer
sudo certbot renew --cert-name digiroominspect.duckdns.org --dry-run
systemctl status certbot.timer --no-pager
```

---

## 15. Routine Deployment Updates from `main`

```bash
cd /opt/digi-room-inspect
git fetch origin
git pull --ff-only origin main
docker compose --env-file .env.prod -f infra/compose.prod.yaml build api worker web
docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api alembic upgrade head
docker compose --env-file .env.prod -f infra/compose.prod.yaml up -d
docker compose --env-file .env.prod -f infra/compose.prod.yaml ps
curl -fsS https://digiroominspect.duckdns.org/api/v1/health/ready
```

> **If `.env.prod` already exists on the server:** Do not overwrite `.env.prod` from `.env.prod.example`. Preserve all existing secrets/settings and only add or update `SESSION_ABSOLUTE_HOURS=168` and `SESSION_IDLE_MINUTES=10080` if needed before running `up -d`.

---

## 16. Troubleshooting Commands

```bash
cd /opt/digi-room-inspect

# Service status & recent logs
docker compose --env-file .env.prod -f infra/compose.prod.yaml ps
docker compose --env-file .env.prod -f infra/compose.prod.yaml logs -f --tail=100 api worker web

# Database & worker heartbeat check
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T db \
  sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT * FROM worker_heartbeats;"'

# Nginx config & TLS cert expiry check
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T web nginx -t
sudo certbot certificates

# Server resource usage (2 GB RAM / 60 GB SSD)
free -h
df -h
docker system df
```
