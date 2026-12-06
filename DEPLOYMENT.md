# Bosco: step-by-step EC2 deployment guide

This guide takes Bosco from nothing to a running, HTTPS-ready web app on one
Ubuntu EC2 instance. It covers the AWS console, SSH from Windows, Redis, the
Python backend, the React frontend, nginx, systemd and TLS, plus updates and
operations.

This is the only deployment document in the repo. It agrees with the repo's
own scripts (`backend/deploy.sh`, `start.sh`, `setup_user_password.sh`,
`systemd.service.example`, `nginx.conf.example`). Run every command as the
`ubuntu` user, and use `sudo` only where the command shows it.

---

## 0. Architecture (what you are building)

```text
Browser ──HTTP(S)──> nginx :80/:443   (only public ports, besides SSH)
                       ├── /        → /var/www/decision-tree   (static Vite build of the React app)
                       └── /api/*   → 127.0.0.1:5000           (Gunicorn → Flask app: backend/wsgi.py)
                                          ├── Redis 127.0.0.1:6379   session metadata + tree JSON (TTL 24h)
                                          ├── backend/df_store/      Parquet DataFrames per user session
                                          ├── backend/uploads/       raw uploaded CSVs
                                          └── S3 (optional)          import/export via IAM role
```

Key facts:

| Item | Value |
| --- | --- |
| Backend | Flask 3 + Flask-JWT-Extended, pandas/numpy/pyarrow, run by Gunicorn (sync workers, default 4, timeout 300 s) |
| Python | **3.10 to 3.12 only** (NumPy 1.26.4 pin). Ubuntu 24.04 ships 3.12. |
| Frontend | React 18 + Vite 5 + Tailwind/shadcn, in `frontend/tree-forge-ui`. Calls the relative `/api`, so it needs no CORS when nginx serves both. |
| Auth | Users live in `backend/.env` → `AUTH_USERS='user:scrypt-hash ...'`. JWT expiry 24 h. One workspace per user (`session_id = "user:<username>"`), so two people sharing one login share, and overwrite, one workspace. **Logging out deletes the workspace.** |
| Session state | Redis holds `session:<id>` keys (with TTL) and a `session_index` ZSET. Heavy DataFrames go to Parquet on local disk. A per-worker LRU cache (`DF_CACHE_MAX_BYTES`) sits in front. An APScheduler job in each worker sweeps orphaned Parquet files every `SESSION_CLEANUP_INTERVAL`. |
| Service name | `decision-tree-api` (systemd) |
| Paths assumed | Linux user `ubuntu`, checkout at `/home/ubuntu/project_iDT_2` |

---

## 1. Launch the EC2 instance (AWS console)

1. **Region:** choose the region closest to the users (`.env` defaults `AWS_REGION=ap-south-1`).
2. **EC2 → Launch instance**
   - **Name:** `bosco-prod`
   - **AMI:** *Ubuntu Server 24.04 LTS (HVM), SSD*, **64-bit (x86)**. 24.04 is recommended because its system Python 3.12 satisfies the pins, so you do not need `uv`.
   - **Instance type:** size it for memory, because pandas plus the per-worker cache are memory-bound.
     | Use | Type | `.env` suggestion |
     | --- | --- | --- |
     | Trial / small CSVs | `t3.medium` (2 vCPU, 4 GiB) | `WEB_CONCURRENCY=2`, `DF_CACHE_MAX_BYTES=536870912` (512 MiB) |
     | **Typical (recommended)** | `t3.large` / `m6i.large` (2 vCPU, 8 GiB) | `WEB_CONCURRENCY=3`, `DF_CACHE_MAX_BYTES=1073741824` (1 GiB) |
     | Larger datasets / more users | `m6i.xlarge` / `r6i.large` (16 GiB) | `WEB_CONCURRENCY=4`, default 2 GiB |

     Rule of thumb: `WEB_CONCURRENCY × DF_CACHE_MAX_BYTES` + roughly 1 GiB per worker for pandas work + 1 GiB for the OS/Redis must fit in RAM.
   - **Key pair:** *Create new key pair* → name `bosco-key`, type **ED25519** (or RSA), format **.pem**. The browser downloads `bosco-key.pem` once. Store it safely (for example `C:\Users\<you>\.ssh\bosco-key.pem`).
   - **Network settings → Edit:**
     - VPC/subnet: default public subnet. **Auto-assign public IP: Enable.**
     - Create security group `bosco-sg` with inbound rules:
       | Type | Port | Source |
       | --- | --- | --- |
       | SSH | 22 | **My IP** (never 0.0.0.0/0) |
       | HTTP | 80 | 0.0.0.0/0 (and ::/0) |
       | HTTPS | 443 | 0.0.0.0/0 (and ::/0) |
     - **Do NOT** open 5000 (Gunicorn) or 6379 (Redis).
   - **Storage:** change the default **8 GiB to 30 GiB or more** of **gp3**. With 8 GiB, installation fails with `No space left on device`. Set *Delete on termination* as you prefer. Add space for the data: Parquet copies of every active user's dataset live here.
   - **Advanced details:**
     - **IAM instance profile:** attach a role only if you use S3 import/export (see step 13).
     - **Metadata version: `V2 only (token required)`**, **Metadata response hop limit: 1**. This matters: `/api/upload` can fetch an arbitrary user-supplied URL server-side, and IMDSv2 stops that from reading the instance's credentials at `169.254.169.254`.
3. **Launch**, then wait for *Instance state = Running* and *Status checks = 2/2*.
4. **Elastic IP (recommended):** EC2 → Elastic IPs → *Allocate* → *Associate* with `bosco-prod`. Without it the public IP changes on every stop/start. Use this IP below as `YOUR_EC2_IP`.
5. **(Optional) DNS:** create an `A` record such as `bosco.example.com → YOUR_EC2_IP` at your DNS provider or Route 53. You need it for HTTPS in step 12.

---

## 2. SSH into the instance (from Windows)

### 2.1 Put the key in `.ssh` and lock it down (PowerShell)

The browser saved the key in `Downloads`. Move it into your `.ssh` folder and
remove every permission except your own read access, because OpenSSH refuses
keys that other users can read. Replace `bosco-key.pem` with your key pair's
file name, which is the name chosen at launch:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.ssh" | Out-Null
Move-Item "$env:USERPROFILE\Downloads\bosco-key.pem" "$env:USERPROFILE\.ssh\bosco-key.pem"
$key = "$env:USERPROFILE\.ssh\bosco-key.pem"
Test-Path $key                                  # must print True
icacls $key /inheritance:r
icacls $key /grant:r "$($env:USERNAME):(R)"
```

Both `icacls` lines must report `Successfully processed 1 files`.

### 2.2 Connect

```powershell
ssh -i "$env:USERPROFILE\.ssh\bosco-key.pem" ubuntu@YOUR_EC2_IP
```

`YOUR_EC2_IP` must be the **Public IPv4 address** (or Elastic IP) from the
instance's *Details* tab. Never use the *Private IPv4 address*: `172.31.x.x`
and other `10.x`/`172.16–31.x`/`192.168.x` addresses only work inside AWS,
and SSH to them from your PC just times out.

Type `yes` at the host fingerprint prompt the first time. The login user for Ubuntu AMIs is **`ubuntu`**.

### 2.3 (Optional) SSH shortcut

Add this to `C:\Users\<you>\.ssh\config`:

```text
Host bosco
    HostName YOUR_EC2_IP
    User ubuntu
    IdentityFile ~/.ssh/bosco-key.pem
    ServerAliveInterval 60
```

Then `ssh bosco` connects, and `scp file bosco:~/` copies files.

**If SSH fails:** a timeout means the security-group port 22 source is not your current IP, or the instance has no public IP. `Permission denied (publickey)` means the wrong key, a user other than `ubuntu`, or a key file with loose permissions. Alternative: EC2 console → *Connect* → *EC2 Instance Connect*.

---

## 3. Base OS preparation (on the instance)

**First check the disk size.** AWS proposes an 8 GiB root volume by default,
which is too small: the OS, packages, swap, Node, `node_modules`, the Python
venv and user data together need more.

```bash
df -h /        # "Size" must be ~29G or more (step 1 asked for 30 GiB)
```

If it shows about 8G, grow it **before continuing**. The instance can keep running:
EC2 → instance → *Storage* tab → volume ID → *Actions → Modify volume* →
size `30`, type `gp3` → *Modify*. Wait for the volume to show *optimizing*
or *completed*, then:

```bash
lsblk                              # find the root disk/partition (usually nvme0n1 / nvme0n1p1)
sudo growpart /dev/nvme0n1 1
sudo resize2fs /dev/nvme0n1p1
df -h /                            # now ~29G
```

Then update the OS and install the packages. `APT` below runs apt
non-interactively, so Ubuntu 24.04's "restart services?" and config-file
dialogs can't stall the session:

```bash
APT="sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"
$APT update
$APT upgrade
sudo timedatectl set-timezone Asia/Kolkata        # or your zone

# Core packages (python3-venv is REQUIRED: without it `python3 -m venv` fails on Ubuntu)
$APT install ca-certificates curl git rsync nginx redis-server \
             python3 python3-venv unzip

python3 --version          # expect Python 3.12.x on Ubuntu 24.04
```

**Swap (strongly recommended on ≤ 8 GiB RAM):** it stops `npm run build` or a large pandas job from being OOM-killed. The swap file uses 4 GiB of **disk**, so only create it after the disk check above shows about 29G.

```bash
# Safe to re-run: does nothing if the swap file already exists
if [ ! -f /swapfile ]; then
  sudo fallocate -l 4G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
fi
sudo swapon --show | grep -q /swapfile || sudo swapon /swapfile
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-swappiness.conf
sudo sysctl --system >/dev/null
free -h                            # "Swap:" row shows 4.0Gi
```

Reboot if the upgrade installed a new kernel (`sudo reboot`, then SSH back in).

---

## 4. Redis (session cache)

Redis was installed in step 3. Configure it for a local-only, memory-bounded session store.

### 4.1 Configure

Copy and paste this whole block. It keeps a backup of the shipped file and
appends Bosco's settings once. Redis uses the **last** occurrence of a
directive, so these override the defaults earlier in the file, and nothing
needs editing by hand:

```bash
sudo cp -n /etc/redis/redis.conf /etc/redis/redis.conf.orig
sudo grep -q '^# --- bosco ---' /etc/redis/redis.conf || sudo tee -a /etc/redis/redis.conf >/dev/null <<'EOF'

# --- bosco ---
# Localhost only (same as Ubuntu's default, stated explicitly)
bind 127.0.0.1 -::1
protected-mode yes
port 6379
# Memory bound. Session JSON is small; 256mb is plenty for many users.
maxmemory 256mb
# Evict only keys WITH a TTL (session:* keys). This preserves the
# session_index ZSET, which has no TTL and drives the cleanup sweep.
maxmemory-policy volatile-lru
# Persistence: keep sessions across restarts (REQUIRED, see below)
appendonly yes
appendfsync everysec
EOF
```

**Why persistence is required:** every `SESSION_CLEANUP_INTERVAL` the backend
deletes every Parquet file in `df_store/` whose `session:*` key is missing
from Redis. If Redis restarts without persistence, all users' uploaded data
is deleted at the next sweep. For the same reason, keep `maxmemory` well
above real usage: an evicted session also loses its data.

Optional password: add `requirepass <long-random-string>` at the end of
`/etc/redis/redis.conf` (`sudo nano /etc/redis/redis.conf`) and put the
same value in `backend/.env` as `REDIS_PASSWORD='<same>'`. On a single host
bound to localhost the password is optional.

Kernel setting that Redis warns about:

```bash
echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-redis.conf
sudo sysctl --system
```

### 4.2 Start and verify

```bash
sudo systemctl enable --now redis-server
sudo systemctl restart redis-server
redis-cli ping                          # → PONG   (add -a '<password>' if you set one)
redis-cli config get maxmemory-policy   # → volatile-lru
redis-cli config get appendonly         # → yes
sudo ss -ltnp | grep 6379               # must show 127.0.0.1 / ::1 only, never 0.0.0.0
```

> Later, to scale out: the backend reads `REDIS_HOST/PORT/DB/PASSWORD` from
> `.env`, so moving to ElastiCache is a config change only. The DataFrame store
> is still local disk, though, so multiple app instances are **not** supported
> yet (`DF_STORE_BACKEND=s3` is not implemented).

---

## 5. Node.js (to build the frontend)

Install Node 22 LTS from NodeSource (Node 24 LTS also works):

```bash
curl -fsSL https://deb.nodesource.com/setup_22.x -o /tmp/nodesource_setup.sh
less /tmp/nodesource_setup.sh            # optional review; press q to exit
sudo bash /tmp/nodesource_setup.sh
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs
node --version && npm --version
```

> Alternative: build the frontend on your PC (`npm ci && npm run build`) and
> copy `dist/` up with `scp -r dist bosco:~/dist`. Then you can skip Node on
> the server, but it is simpler to build on the server.

---

## 6. Get the code onto the instance

The repo is `https://github.com/rahuld86/iDT_live.git` (branch `main`).

### 6.1 If the repo is private: use a read-only deploy key

```bash
ssh-keygen -t ed25519 -C "bosco-ec2-deploy" -f ~/.ssh/github_deploy -N ""
cat ~/.ssh/github_deploy.pub
```

On GitHub, go to repo → *Settings → Deploy keys → Add deploy key*, paste the public key, and leave *Allow write access* **unchecked**. Then:

```bash
cat >> ~/.ssh/config <<'EOF'
Host github.com
    IdentityFile ~/.ssh/github_deploy
    IdentitiesOnly yes
EOF
chmod 600 ~/.ssh/config
ssh -T git@github.com                     # "Hi ...! You've successfully authenticated"
```

### 6.2 Clone

```bash
cd ~
git clone git@github.com:rahuld86/iDT_live.git project_iDT_2        # private (deploy key)
# or: git clone https://github.com/rahuld86/iDT_live.git project_iDT_2   # public
cd ~/project_iDT_2
git log -1 --oneline

# Layout sanity check: all four must succeed silently
test -f backend/app.py && test -f backend/deploy.sh && \
test -f frontend/tree-forge-ui/package.json && test -f backend/systemd.service.example && echo OK
```

---

## 7. Backend: install, configure, create users

### 7.1 Install dependencies

Run this as `ubuntu`, **never with sudo**:

```bash
cd ~/project_iDT_2/backend
./deploy.sh
```

If this prints `Permission denied`, the checkout predates the commit that marks the scripts executable: run `git pull` (or `bash deploy.sh` once).

`deploy.sh` creates `venv/` with Python 3.12, installs the pinned
`requirements.txt` (binary wheels only for pandas/numpy/pyarrow), runs
`pip check`, creates `uploads/ df_store/ run/`, and copies `env.example` →
`.env` only when `.env` does not already exist.

Expected tail: `No broken requirements found` and `Created .env ...`.

### 7.2 Create the login user(s) and the JWT secret

```bash
./setup_user_password.sh idfcuser           # prompts for the password twice
./setup_user_password.sh anotheruser        # optional additional users
# ./setup_user_password.sh idfcuser --reset # change an existing password
```

This writes `JWT_SECRET_KEY` (random, at least 32 characters) and a scrypt hash into `AUTH_USERS` in `.env`.

### 7.3 Edit `.env`

```bash
nano ~/project_iDT_2/backend/.env
```

Review and set at least these. The file is **sourced by Bash**, so single-quote any value that contains `$`, spaces or shell characters, and don't use `export`:

```dotenv
FLASK_ENV=production
FLASK_DEBUG=False

# The public origin the browser uses (no trailing slash, no /api)
CORS_ORIGINS='http://YOUR_EC2_IP'            # later: 'https://bosco.example.com'

PORT=5000
WEB_CONCURRENCY=3                            # see sizing table in step 1
GUNICORN_TIMEOUT=300

REDIS_HOST=127.0.0.1
REDIS_PORT=6379
REDIS_DB=0
# REDIS_PASSWORD='...'                       # only if you set requirepass in step 4

SESSION_TTL_SECONDS=86400
SESSION_CLEANUP_INTERVAL=3600

DF_STORE_BACKEND=disk                        # 's3' is NOT implemented
DF_STORE_DIR='./df_store'
DF_CACHE_MAX_BYTES=1073741824                # PER WORKER

AWS_REGION=ap-south-1                        # region of your S3 bucket, if used
# Leave AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY commented: use the IAM role
```

Leave `JWT_SECRET_KEY` and `AUTH_USERS` as the helper wrote them. Then:

```bash
chmod 600 ~/project_iDT_2/backend/.env
```

### 7.4 Prove the backend in the foreground

```bash
cd ~/project_iDT_2/backend
./start.sh
```

Wait for `Listening at: http://127.0.0.1:5000` and `Booting worker` lines.
`start.sh` refuses to start, with a clear message, if the venv, `.env`, the JWT
secret or `AUTH_USERS` is missing or invalid.

In a **second SSH session**:

```bash
curl -i http://127.0.0.1:5000/api/health
# HTTP/1.1 200 ... {"message":"Decision Tree API is running","status":"healthy"}

# Optional: real login test (replace the password)
curl -s -X POST http://127.0.0.1:5000/api/login \
     -H 'Content-Type: application/json' \
     -d '{"username":"idfcuser","password":"YOUR_PASSWORD"}' | head -c 200; echo
```

Then go back to the first session and press **Ctrl+C** to stop it. Never run the
manual server and the systemd service at the same time.

---

## 8. Backend as a systemd service

```bash
sudo cp ~/project_iDT_2/backend/systemd.service.example /etc/systemd/system/decision-tree-api.service
sudo nano /etc/systemd/system/decision-tree-api.service
```

Check these lines (they are already correct for the default paths):

```ini
After=network-online.target redis-server.service
User=ubuntu
WorkingDirectory=/home/ubuntu/project_iDT_2/backend
ExecStart=/bin/bash /home/ubuntu/project_iDT_2/backend/start.sh
Restart=on-failure
```

Don't add `EnvironmentFile=`, because `start.sh` loads `.env` itself.

```bash
sudo systemd-analyze verify /etc/systemd/system/decision-tree-api.service
sudo systemctl daemon-reload
sudo systemctl enable --now decision-tree-api
sleep 5
sudo systemctl status decision-tree-api --no-pager -l
sudo ss -ltnp | grep ':5000'                     # 127.0.0.1:5000 gunicorn
curl -i http://127.0.0.1:5000/api/health         # 200
```

If the health check fails: `sudo journalctl -u decision-tree-api -n 100 --no-pager -l`.

---

## 9. Frontend: build and publish the static files

```bash
cd ~/project_iDT_2/frontend/tree-forge-ui
npm ci                     # uses package-lock.json
npm run build              # outputs dist/
test -s dist/index.html && echo BUILD_OK
```

Do **not** set `VITE_API_BASE_URL` for this layout. The app defaults to `/api` on the same origin.

Publish to nginx's web root:

```bash
sudo mkdir -p /var/www/decision-tree
sudo rsync -a --delete dist/ /var/www/decision-tree/
sudo chown -R root:root /var/www/decision-tree
sudo find /var/www/decision-tree -type d -exec chmod 755 {} +
sudo find /var/www/decision-tree -type f -exec chmod 644 {} +
```

(`rsync --delete` removes stale hashed assets from earlier builds.)

---

## 10. nginx (reverse proxy and static hosting)

```bash
sudo cp ~/project_iDT_2/backend/nginx.conf.example /etc/nginx/sites-available/decision-tree
sudo nano /etc/nginx/sites-available/decision-tree
```

- `server_name _;` works for IP-only access. Set it to `bosco.example.com` once you have DNS.
- `root /var/www/decision-tree;` and `proxy_pass http://127.0.0.1:5000;` (no trailing slash, so the `/api` prefix is kept, which Flask expects).
- The template already sets 300 s proxy timeouts (they match `GUNICORN_TIMEOUT`) and `client_max_body_size 1024m` (keep it equal to `MAX_UPLOAD_MB` in `.env`).

Enable it, and **remove Ubuntu's default site**. Both sites declare
`listen 80 default_server`, so `nginx -t` fails if both are enabled:

```bash
sudo ln -sfn /etc/nginx/sites-available/decision-tree /etc/nginx/sites-enabled/decision-tree
sudo rm -f /etc/nginx/sites-enabled/default          # it's only a symlink; the original stays in sites-available
sudo nginx -t                                        # must say "test is successful"
sudo systemctl enable nginx
sudo systemctl restart nginx                         # restart (not reload): works even if nginx isn't running yet

curl -I http://127.0.0.1/                 # 200, text/html
curl -i http://127.0.0.1/api/health       # 200 JSON through the proxy
```

Now open **`http://YOUR_EC2_IP/`** in a browser and log in.

---

## 11. Smoke test (do this after every deploy)

1. `http://YOUR_EC2_IP/` loads (no blank page; DevTools → Network shows no 404 assets).
2. Log in with the user from step 7.2.
3. Upload a small CSV (the repo has `diabetes.csv` and `housing.csv`), pick a target and data types, then build a tree.
4. Split/expand a node, then export or download the tree.
5. Close the tab and reopen the site **without logging out**: the tree should still be there, because the workspace persists in Redis plus `df_store` for `SESSION_TTL_SECONDS` of inactivity.
6. On the server, `redis-cli --scan --pattern 'session:*'` lists your session, `ls ~/project_iDT_2/backend/df_store` shows a folder for it, and `sudo journalctl -u decision-tree-api -n 50` shows no tracebacks.
7. Click **Log out**: the `session:user:<name>` key and its `df_store` folder are deleted. That is expected behaviour.

---

## 12. HTTPS with Let's Encrypt (needs a domain name)

Requirements: the DNS `A` record points at the Elastic IP, port 80 and 443 are open, and `server_name bosco.example.com;` is set in the nginx site.

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d bosco.example.com --redirect -m you@example.com --agree-tos
sudo certbot renew --dry-run          # auto-renew timer is installed by the package
```

Then update `.env`:

```dotenv
CORS_ORIGINS='https://bosco.example.com'
```

(CORS only matters if a frontend on a *different* origin calls this API, for
example the Render-hosted UI at `https://idt-ui.onrender.com`. List extra
origins comma-separated, with no spaces. That frontend must be built with
`VITE_API_BASE_URL=https://bosco.example.com/api`.)

```bash
sudo systemctl restart decision-tree-api
```

Optional: once HTTPS works, add
`add_header Strict-Transport-Security "max-age=31536000" always;` to the 443
server block.

---

## 13. Optional: S3 import/export

1. IAM → Roles → *Create role* → trusted entity **EC2** → attach an inline policy that is scoped to your bucket/prefix:
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       { "Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"],
         "Resource": "arn:aws:s3:::YOUR_BUCKET/bosco/*" },
       { "Effect": "Allow", "Action": "s3:ListBucket",
         "Resource": "arn:aws:s3:::YOUR_BUCKET",
         "Condition": { "StringLike": { "s3:prefix": "bosco/*" } } }
     ]
   }
   ```
   Add `kms:Decrypt`/`kms:GenerateDataKey` if the bucket uses SSE-KMS.
2. EC2 → instance → *Actions → Security → Modify IAM role* → attach it.
3. In `.env`, set `AWS_REGION` to the bucket's region, keep the `AWS_ACCESS_KEY_ID/SECRET` lines **commented** (boto3 then uses the role), set `S3_ALLOWED_PREFIXES='s3://YOUR_BUCKET/bosco/'` (users can only read and write S3 under these prefixes; S3 is refused when it is empty), and restart the service.
4. Test from the instance: `aws s3 ls s3://YOUR_BUCKET/bosco/` (install with `sudo snap install aws-cli --classic`).

---

## 14. Updating to a new version

Never edit tracked files on the server. Make changes on your PC, push them,
and pull on the server. If `git status --short` shows changes, keep them before
pulling (never `git reset --hard`):

```bash
cd ~/project_iDT_2
git status --short
# Only if it printed anything:
git diff > ~/server-local-changes-$(date +%F-%H%M).patch
git stash push -u -m "server changes $(date +%F-%H%M)"
```

Then update:

```bash
cd ~/project_iDT_2
cp -p backend/.env ~/env-backup-$(date +%F-%H%M).bak
git rev-parse --short HEAD > ~/last-good-commit.txt
git pull --ff-only origin main
git diff --stat "$(cat ~/last-good-commit.txt)" HEAD   # shows which parts changed (empty = nothing new)
```

If anything under `backend/` changed:

```bash
cd ~/project_iDT_2/backend && ./deploy.sh && sudo systemctl restart decision-tree-api
sleep 5 && curl -fsS http://127.0.0.1:5000/api/health && echo
```

If anything under `frontend/` changed:

```bash
cd ~/project_iDT_2/frontend/tree-forge-ui && npm ci && npm run build && test -s dist/index.html \
  && sudo rsync -a --delete dist/ /var/www/decision-tree/ && echo FRONTEND_DEPLOYED
```

nginx serves the new static files immediately, with no reload needed. Only after
changing the nginx *config* run `sudo nginx -t && sudo systemctl reload nginx`.

Then rerun the smoke test (step 11).

**Rollback:** `git checkout $(cat ~/last-good-commit.txt)`, then rerun the backend and frontend commands above. The checkout stays pinned to that commit, so later pulls do nothing. When a fix has been pushed, return with `git checkout main && git pull --ff-only origin main`, then redeploy.

`deploy.sh` keeps `.env` and `df_store/`. Uploaded files are no longer stored on the server (see 14.2). Restarting the service clears only the in-process caches. Redis sessions and Parquet files survive.

### 14.1 Recreating the Python virtual environment

Do this only if `deploy.sh` or `start.sh` reports an unsupported Python (for
example a venv built with Python 3.13/3.14) or the venv is broken. It does not
touch `.env` or user data:

```bash
sudo systemctl stop decision-tree-api
cd ~/project_iDT_2/backend
mv venv "venv-backup-$(date +%Y%m%d%H%M%S)"
./deploy.sh                                  # builds a fresh venv with Python 3.12
venv/bin/python --version                    # must be 3.10–3.12
sudo systemctl start decision-tree-api
curl -fsS http://127.0.0.1:5000/api/health && echo
```

If the instance has no Python 3.10–3.12 at all (not the case on Ubuntu 24.04),
install `uv` with `curl -LsSf https://astral.sh/uv/install.sh | sh` and rerun
`./deploy.sh`. It then creates a Python 3.12 venv through `uv`.

### 14.2 Deploying the December 2026 update (data checks, split fixes, no stored uploads)

This release changes both the backend and the frontend. It adds no new Python
or npm packages and no new required `.env` settings.

**1. On your PC: commit and push**

```bash
cd project_iDT_2
git add -A
git commit -m "Data checks, split fixes, compact tree UI, no stored uploads"
git push origin main
```

**2. On the instance: pull, then deploy the backend and frontend**

```bash
cd ~/project_iDT_2
git rev-parse --short HEAD > ~/last-good-commit.txt      # for rollback
git pull --ff-only origin main

# Backend
cd ~/project_iDT_2/backend && ./deploy.sh && sudo systemctl restart decision-tree-api
sudo systemctl status decision-tree-api --no-pager      # should say "active (running)"
sleep 5 && curl -fsS http://127.0.0.1:5000/api/health && echo

# Frontend
cd ~/project_iDT_2/frontend/tree-forge-ui && npm ci && npm run build && test -s dist/index.html   && sudo rsync -a --delete dist/ /var/www/decision-tree/ && echo FRONTEND_DEPLOYED
sudo chown -R root:root /var/www/decision-tree
sudo find /var/www/decision-tree -type d -exec chmod 755 {} +
sudo find /var/www/decision-tree -type f -exec chmod 644 {} +
```

If the restart fails with `Already running on PID ...`, a manually started
Gunicorn is still running. Stop it, then restart the service:

```bash
cd ~/project_iDT_2/backend && ./stop.sh && sudo systemctl restart decision-tree-api
```

**3. Remove the old saved uploads.** Uploaded CSVs are now read from a
temporary file and deleted straight away, so `backend/uploads/` is no longer
used:

```bash
rm -rf ~/project_iDT_2/backend/uploads
```

**4. Check it in the browser** (hard-refresh with Ctrl+Shift+R), then run the smoke test (step 11):

- Upload a CSV, set the target and build a tree. ID-like and zero-variance columns should be set to **Drop** (shown in red).
- Import a saved tree JSON. The dialog now also asks for the CSV the tree was built on and lists the columns it must contain.

**What changes for users**

- Importing a saved tree needs its data CSV uploaded again. The import is rejected, with the reasons listed, if a column the tree uses is missing or a numerical column contains text. Extra columns are ignored.
- Uploads are rejected, with the reasons listed, for blank or duplicate column names, spreadsheet-formula content (e.g. `=...`, `@SUM(...)`) or script content. Columns that clash with internal names (`count`, `sum`, `node_number`, ...) are renamed (`count_`, ...), and the rename is saved with the tree.
- Optional: `ALLOW_PRIVATE_URLS=true` in `backend/.env` allows URL imports from private or internal addresses. They are blocked by default.

**Rollback:** as in step 14: `git checkout $(cat ~/last-good-commit.txt)`, then rerun the backend and frontend commands above.

---

### 14.3 Deploying the audit-fix update (December 2026)

This release fixes the issues found in the code audit. It needs **three new
`.env` settings** and one nginx change; there are no new Python or npm packages
for production (test-only packages moved to `requirements-dev.txt`).

**1. On your PC: commit and push** (as in 14.2).

**2. On the instance: update `.env`** (`nano ~/project_iDT_2/backend/.env`) and add:

```bash
S3_ALLOWED_PREFIXES='s3://YOUR_BUCKET/bosco/'   # where users may import/export; empty = S3 off
MAX_UPLOAD_MB=1024                             # largest upload / URL download
CORS_ORIGINS=''                                # leave empty behind nginx ("*" is no longer accepted)
```

Optional: `LOGIN_MAX_FAILURES=10` (failed logins per user and address before a
15-minute lockout). `ALLOW_LOCAL_PATHS` must stay unset/false in production.
The app now **refuses to start** if `JWT_SECRET_KEY` is missing, shorter than
16 characters or the old placeholder; run `./setup_user_password.sh USER` if so.
Users with bcrypt (`$2b$...`) hashes cannot log in (they never could); reset
them with `./setup_user_password.sh USER --reset`.

**3. Update nginx's upload limit** to match `MAX_UPLOAD_MB`:

```bash
sudo sed -i 's/client_max_body_size 0;/client_max_body_size 1024m;/' /etc/nginx/sites-available/decision-tree
sudo nginx -t && sudo systemctl reload nginx
```

**4. Pull and deploy the backend and frontend** exactly as in 14.2 step 2.

**5. Tighten file permissions created by the old `umask = 0`:**

```bash
chmod -R o-rwx ~/project_iDT_2/backend/df_store
```

**What changes for users**

- *Find Split*, *Auto train*, *Force/Edit split* and *Paste* on a node that already has a subtree ask for confirmation, replace the subtree in one step (a failed action leaves the tree unchanged), and offer **Undo** in the notification.
- Manual splits are rejected if a value would land in no branch or in two branches.
- The target step checks the whole file: a Yes/No target is suggested as classification, the user picks which value is the event, a target with more than 2 values cannot be used for classification, text cannot be used for regression, and rows without a target are left out (with a notice).
- Auto-build tries the next-best variables when the best one cannot be split, and very rare categories are pooled so high-cardinality columns no longer look artificially strong.
- Exported Python and SQL code is valid and gives the same node as the app for every row.
- An expired login returns to the sign-in page; two simultaneous actions on the same workspace no longer overwrite each other (the second waits, or gets "still running").
- Server errors show a short reference code; the details are in `journalctl -u decision-tree-api`.

## 15. Operations cheat sheet

```bash
# Status / logs
sudo systemctl status decision-tree-api nginx redis-server --no-pager
sudo journalctl -u decision-tree-api -f            # live backend logs
sudo tail -f /var/log/nginx/access.log /var/log/nginx/error.log

# Restart
sudo systemctl restart decision-tree-api
sudo systemctl reload nginx

# Redis
redis-cli ping
redis-cli info memory | grep used_memory_human
redis-cli zcard session_index                      # tracked sessions

# Disk / memory
df -h /; du -sh ~/project_iDT_2/backend/{df_store,uploads}; free -h
```

**Housekeeping:**

- **`backend/uploads/` grows forever, and that is deliberate for now.** The scheduler cleans only `df_store`. Do **not** add a blanket cleanup job: an exported tree JSON records the server path of its uploaded CSV (`uploads/<uuid>_<name>.csv`), and **Import tree** reads that file again. Deleting an upload breaks re-importing every tree built from it. Watch the folder with `du -sh ~/project_iDT_2/backend/uploads`, size the EBS volume for it, and grow the volume if needed (EC2 → Volumes → *Modify*, then `sudo growpart /dev/nvme0n1 1 && sudo resize2fs /dev/nvme0n1p1`). Trees whose data comes from `s3://` paths do not depend on this folder.
- **Backups:** turn on EBS snapshots (EC2 → Lifecycle Manager → daily policy for the volume). They cover `uploads/`, `df_store/` and the Redis data in `/var/lib/redis`. Keep a copy of `backend/.env` somewhere safe outside the instance.
- **OS patches:** `sudo apt update && sudo apt -y upgrade` monthly. Ubuntu's `unattended-upgrades` handles security fixes by default.
- **Monitoring:** CloudWatch alarm on `StatusCheckFailed` and on CPU; consider the CloudWatch agent for memory/disk.
- **Logs** go to the journal. Cap their size with `sudo journalctl --vacuum-size=500M`, or set `SystemMaxUse=500M` in `/etc/systemd/journald.conf`.

---

## 16. Quick troubleshooting

| Symptom | Likely cause → fix |
| --- | --- |
| `No space left on device` (apt, npm, pip) | Root volume is still 8 GiB. Free space (`sudo swapoff /swapfile && sudo rm /swapfile; sudo apt clean`), repair dpkg (`sudo dpkg --configure -a && sudo apt -f install -y`), grow the volume (step 3), recreate swap. |
| `ssh: connect ... timed out` | SG port 22 not allowing your current IP, or the public IP changed (use an Elastic IP). |
| `deploy.sh`: `ensurepip is not available` / venv fails | `sudo apt install python3-venv` (step 3). |
| Service restart loop, `Configure JWT_SECRET_KEY` / `AUTH_USERS` | Rerun `./setup_user_password.sh <user>`; check single quotes in `.env`. Run `./start.sh` by hand to see the exact message. |
| `Unsupported venv Python` | Step 14.1. |
| `Address already in use` on 5000 | A manual `./start.sh` is still running: `sudo ss -ltnp \| grep 5000`, stop that process (Ctrl+C in its session). Don't kill unknown processes. |
| Login returns 401 | Wrong password, or the service started before the user was added: `sudo systemctl restart decision-tree-api`. Reset with `./setup_user_password.sh <user> --reset`. |
| `git pull` refuses: local changes would be overwritten | Save them with the patch + stash commands in step 14, then pull. |
| S3 `AccessDenied` | Role not attached, policy prefix or region wrong, or static AWS keys in `.env` overriding the role. |
| `nginx -t`: duplicate default server | `sudo rm /etc/nginx/sites-enabled/default`. |
| 502 Bad Gateway | Gunicorn not running: `journalctl -u decision-tree-api`, `curl 127.0.0.1:5000/api/health`. |
| 504 / request dies on big trees | Raise `GUNICORN_TIMEOUT` **and** the nginx `proxy_read_timeout` together. |
| API returns 503 | Redis unreachable: `redis-cli ping`, check `REDIS_*` in `.env`. |
| "Session data expired, please re-upload" | Parquet file removed (TTL sweep) or `df_store` not writable. Re-upload. |
| Workers killed / `MemoryError` | Lower `WEB_CONCURRENCY` / `DF_CACHE_MAX_BYTES`, add swap, or move to a larger instance. |
| Blank page | Wrong nginx `root`, or `dist/` not copied. Check `/var/log/nginx/error.log`. |
| `npm ci` / `npm run build` killed | Out of memory: add swap (step 3). |

Never paste `.env`, passwords, JWT secrets, password hashes or AWS keys into chat or tickets.
