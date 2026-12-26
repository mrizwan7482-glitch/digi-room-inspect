# Home2 · Digi Room Inspect — AWS Lightsail Deployment Guide

Production deployment guide for **AWS Lightsail (Mumbai `ap-south-1`, 2 GB RAM / 60 GB SSD, Ubuntu 24.04 LTS)** using Docker Compose (`infra/compose.prod.yaml`), local SSD storage (no S3 required), 60-day raw photo retention, permanent PDF archive, and Let's Encrypt HTTPS (required for mobile camera & Chrome **Install app** PWA).

---

## 1. Create Lightsail Instance & Point Domain

1. In the **AWS Lightsail Console**, create an instance:
   - **Region**: Mumbai (`ap-south-1`)
   - **Blueprint**: **OS Only → Ubuntu 24.04 LTS**
   - **Plan**: **2 GB RAM / 2 vCPU / 60 GB SSD**
2. Go to **Networking**:
   - Attach a **Static IP** (free while attached to the running instance).
   - Under **IPv4 Firewall**, allow only:
     - `22` (SSH — restrict to your IP if possible)
     - `80` (HTTP — needed for Let's Encrypt & HTTPS redirect)
     - `443` (HTTPS)
   - Keep `5432` (PostgreSQL) and `8000` (API) closed to the public.
3. Turn on **Automatic Snapshots** in Lightsail (**Snapshots → Automatic snapshots**) for daily full-server backups (OS + PostgreSQL + photos + PDFs).
4. At your domain DNS provider, add an **`A` record**:
   - **Host**: `inspect` (for `inspect.yourdomain.com`) or `@`
   - **Value**: your **Lightsail Static IP**
   - **TTL**: `300`
   Verify DNS resolves before issuing SSL:
   ```bash
   dig +short inspect.yourdomain.com
   ```

---

## 2. Prepare Server (Swap, Docker, Certbot)

SSH into your Lightsail instance as `ubuntu`:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y git curl ca-certificates certbot

# Add 2 GB swap from existing 60 GB SSD ($0 cost, prevents OOM during Docker builds & Chromium PDF renders)
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
free -h

# Install Docker Engine + Docker Compose v2
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker
docker --version && docker compose version
```

---

## 3. Clone Repository & Configure `.env.prod`

```bash
sudo mkdir -p /opt/digi-room-inspect
sudo chown "$USER":"$USER" /opt/digi-room-inspect
git clone <YOUR_GIT_REPO_URL> /opt/digi-room-inspect
cd /opt/digi-room-inspect

cp .env.prod.example .env.prod
chmod 600 .env.prod

# Generate a strong PostgreSQL password
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Edit `.env.prod` (`nano .env.prod`) and verify every value:

```env
APP_ENV=production
DOMAIN=inspect.yourdomain.com
PUBLIC_BASE_URL=https://inspect.yourdomain.com
COOKIE_SECURE=true
TRUSTED_ORIGINS=https://inspect.yourdomain.com

POSTGRES_DB=digi_room_inspect
POSTGRES_USER=dri_app
POSTGRES_PASSWORD=<PASTE_GENERATED_PASSWORD>
DB_HOST=db
DB_PORT=5432

DEFAULT_TIMEZONE=Asia/Kolkata
DEFAULT_REPORT_SEND_TIME=00:05

# Local SSD storage (shared volume between api and worker; no S3 needed)
STORAGE_BACKEND=local
LOCAL_STORAGE_ROOT=/var/lib/digi-room-inspect/private

# Email (example: Gmail SMTP with App Password)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USERNAME=your-email@gmail.com
SMTP_PASSWORD=your-16-char-app-password
SMTP_FROM=your-email@gmail.com

MAX_PDF_ATTACHMENT_BYTES=8388608
PHOTO_RETENTION_DAYS=60
```

> **Notes:**
> - `PHOTO_RETENTION_DAYS=60` keeps raw inspection JPEGs for **2 months** (~2.5–5 GB) and automatically deletes raw JPEGs older than 60 days once reports exist.
> - **PDF reports are kept permanently** (~7–10 GB over 2 years), fitting easily inside the 60 GB SSD.
> - If using Gmail SMTP, generate a **Google App Password** (with 2-Step Verification enabled) for `SMTP_PASSWORD`.

---

## 4. Issue SSL Certificate (HTTPS)

Port `80` is free before starting Nginx, so obtain the Let's Encrypt certificate cleanly:

```bash
sudo certbot certonly --standalone -d inspect.yourdomain.com --agree-tos -m you@yourdomain.com --non-interactive
```

---

## 5. Build, Migrate Database, Create Admin & Start

```bash
cd /opt/digi-room-inspect

# 1. Start PostgreSQL first
docker compose --env-file .env.prod -f infra/compose.prod.yaml up -d --build db

# 2. Run database migrations
docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api alembic upgrade head

# 3. Create your initial Super Admin / Admin account
docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api python -m app.cli create-admin

# 4. (Optional) Seed Home2 Apartments & Home2 Residency properties + rooms
docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api python -m app.cli reset-seed-properties --yes

# 5. Start API, background Worker (PDF + email + retention), and Nginx Web UI
docker compose --env-file .env.prod -f infra/compose.prod.yaml up -d --build
docker compose --env-file .env.prod -f infra/compose.prod.yaml ps
```

Verify health:

```bash
curl -fsS https://inspect.yourdomain.com/api/v1/health/ready
```

---

## 6. Post-Deploy Verification Checklist

1. **Login**: Open `https://inspect.yourdomain.com` in Chrome — confirm the warm orange/gold **Home2** logo & favicon load cleanly.
2. **PWA Install ("Install app")**:
   - **Desktop Chrome / Edge**: Click the **Install** icon in the address bar.
   - **Android Chrome**: Tap `⋮` → **Add to Home screen / Install app**.
   - **iPhone Safari**: Tap **Share** → **Add to Home Screen**.
3. **Email verification (for daily report emails)**: Verify any Admin user email who should receive daily PDFs from **Users & Audit**.
4. **PDF & Email test**: Open **Properties → Edit & configure** and **Daily reports → Generate daily PDF** to confirm Playwright Chromium generates PDFs cleanly.

---

## 7. Automated DB Backups & SSL Renewal

### Daily PostgreSQL dump (14-day retention)

Create `/usr/local/bin/dri-pg-backup.sh`:

```bash
sudo tee /usr/local/bin/dri-pg-backup.sh >/dev/null <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
BACKUP_DIR=/var/backups/digi-room-inspect
mkdir -p "$BACKUP_DIR"
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml exec -T db \
  pg_dump -U dri_app -Fc digi_room_inspect > "$BACKUP_DIR/dri_$(date +%F).dump"
find "$BACKUP_DIR" -name 'dri_*.dump' -mtime +14 -delete
EOF
sudo chmod +x /usr/local/bin/dri-pg-backup.sh
```

Schedule it daily at `02:30` via cron (`crontab -e`):

```cron
30 2 * * * /usr/local/bin/dri-pg-backup.sh
```

*(Lightsail **Automatic Snapshots** backs up `/var/backups/digi-room-inspect` and the `storage_data` volume containing all photos and PDFs.)*

### SSL Certificate Renewal

Certbot installs a systemd timer automatically. Add a hook so Nginx reloads after renewal:

```bash
sudo mkdir -p /etc/letsencrypt/renewal-hooks/deploy
sudo tee /etc/letsencrypt/renewal-hooks/deploy/reload-dri-web.sh >/dev/null <<'EOF'
#!/usr/bin/env bash
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml restart web
EOF
sudo chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-dri-web.sh
```

---

## 8. Routine Operations & Updates

### View logs
```bash
cd /opt/digi-room-inspect
docker compose --env-file .env.prod -f infra/compose.prod.yaml logs -f --tail=100 api worker web
```

### Deploy a new git commit
```bash
cd /opt/digi-room-inspect
git pull
docker compose --env-file .env.prod -f infra/compose.prod.yaml build api worker web
docker compose --env-file .env.prod -f infra/compose.prod.yaml run --rm api alembic upgrade head
docker compose --env-file .env.prod -f infra/compose.prod.yaml up -d
```
