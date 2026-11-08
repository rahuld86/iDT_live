# EC2 deployment runbook

This is the operational runbook for deploying this repository to one Ubuntu EC2
instance. It is written against the current repository scripts and configuration.
It covers the single-instance layout: nginx serves the Vite frontend, proxies
`/api` to Gunicorn, Redis stores session metadata, and Parquet datasets live on
the instance's disk.

Commands assume the Linux user is `ubuntu` and the checkout is
`/home/ubuntu/project_iDT_2`. Change paths and the service `User` if your setup
differs. Run application commands as `ubuntu`; use `sudo` only for operating
system packages and system services.

## 1. What a healthy deployment looks like

```text
Browser --HTTP/HTTPS--> nginx :80/:443
                           |-- /       -> /var/www/decision-tree (Vite build)
                           `-- /api/*  -> 127.0.0.1:5000 (Gunicorn / Flask)
                                                   |-- Redis on localhost
                                                   `-- Parquet files in backend/df_store
```

Gunicorn and Redis must not be exposed through the EC2 security group. The
frontend uses the relative API URL `/api`, which makes browser requests
same-origin when nginx serves both parts. This avoids production CORS setup.

Treat these as separate deployment gates; do not declare success from systemd's
`active` line alone:

1. `start.sh` passes environment validation.
2. A Gunicorn process listens on `127.0.0.1:5000`.
3. `curl http://127.0.0.1:5000/api/health` returns HTTP 200 and healthy JSON.
4. nginx passes `nginx -t` and serves the built frontend.
5. The public URL loads, login succeeds, and a small CSV can be imported and a
   tree built.

When systemd shows `active (running)` with `venv/bin/python -` as a process and
there is no listener on port 5000, the startup validation script is still
running or Gunicorn has not been launched. The health check is the decisive
gate. If it fails, inspect the journal before making another change.

## 2. Instance, access, and storage prerequisites

Use an Ubuntu x86_64 EC2 instance. Size CPU, RAM, and disk for the actual data
and workload. The repository's default cache is 2 GiB **per Gunicorn worker**;
four workers could use up to 8 GiB for caches alone, in addition to pandas,
training, Redis, the operating system, and temporary import data. On a small
instance, lower `WEB_CONCURRENCY` and `DF_CACHE_MAX_BYTES` in `.env` before
starting.

Attach a persistent EBS volume with enough room for the checkout, Python/npm
dependencies, uploads, Parquet session datasets, logs, and backups. Data in
`backend/df_store` and `backend/uploads` is local disk data; it is not replicated
to Redis or automatically backed up. Configure EBS snapshots or another backup
process before storing important user data. Avoid instance-store-only data for
anything that must survive instance replacement.

Configure the EC2 security group:

- SSH TCP 22: only administrator IP ranges.
- HTTP TCP 80: public if the app is public.
- HTTPS TCP 443: public if HTTPS is enabled.
- Do not add inbound rules for 5000 or 6379.

Use a key pair already associated with the instance. A new EC2 key pair does
not automatically grant access to an existing instance. Connect with `ubuntu`
for Ubuntu images:

```powershell
ssh -i "C:\path\to\instance-key.pem" ubuntu@YOUR_EC2_PUBLIC_IP
```

After connecting, verify the operating system and available disk/RAM:

```bash
whoami
lsb_release -a
df -h
free -h
```

## 3. Install system packages and language runtimes

Install nginx, Redis, Git, and basic download certificates:

```bash
sudo apt update
sudo apt install -y ca-certificates curl git nginx redis-server
sudo systemctl enable --now redis-server
redis-cli ping
```

Expected Redis response: `PONG`. Keep Redis bound to localhost. If Redis
requires a password, configure that same password in `backend/.env`; the default
single-instance setup does not require one.

The backend pins NumPy 1.26.4 and other binary dependencies and supports Python
3.10 through 3.12. Use Python 3.12. Do not replace Ubuntu's system Python or
try to compile these pinned packages under Python 3.13/3.14. The repository's
`backend/deploy.sh` uses an existing compatible venv, `python3.12`, a compatible
`python3`, or `uv` to install Python 3.12 when needed.

Install `uv` for the `ubuntu` user if no supported Python is available:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
"$HOME/.local/bin/uv" python install 3.12
```

Install Node.js 22 LTS (or another supported LTS release) for frontend builds.
Use the current official Node.js installation instructions for Ubuntu, then
verify:

```bash
node --version
npm --version
```

## 4. Clone the correct repository and branch

Use the canonical repository URL and the branch connected to your release
process (the examples use `main`):

```bash
cd ~
git clone https://github.com/rahuld86/iDT_live.git project_iDT_2
cd ~/project_iDT_2
git status --short --branch
git log -1 --oneline
```

If the repository is private, configure a deploy key or another read-only Git
credential method on the instance. Do not put a personal access token directly
in the remote URL or shell history.

Check that the clone has the expected layout:

```bash
test -f backend/app.py
test -f backend/deploy.sh
test -f frontend/tree-forge-ui/package.json
test -f backend/systemd.service.example
```

Do not use an extra nested checkout such as
`~/project_iDT_2/project_iDT_2`; all later commands assume the four checks above
pass from `~/project_iDT_2`.

## 5. Prepare backend runtime and configuration

Install backend dependencies and create runtime directories:

```bash
cd ~/project_iDT_2/backend
chmod +x deploy.sh start.sh stop.sh setup_user_password.sh
./deploy.sh
```

The script must be run as `ubuntu`, not root. It creates/reuses `venv`, installs
the pinned `requirements.txt`, requires binary wheels for NumPy, pandas, and
PyArrow, runs `pip check`, creates `uploads/`, `df_store/`, and `run/`, and
creates `.env` from `env.example` only if `.env` does not already exist. It does
not configure a production login or start the service.

Inspect only safe settings in the env file; never paste it into chat or a ticket:

```bash
cd ~/project_iDT_2/backend
chmod 600 .env
nano .env
```

Set `PORT=5000`, sensible `WEB_CONCURRENCY`, and `DF_CACHE_MAX_BYTES` for the
instance. Set `GUNICORN_TIMEOUT` high enough for expected synchronous import and
tree-building requests. Set Redis host/port/password if your Redis config
requires it. The `.env` file is trusted Bash syntax because `start.sh` sources
it; single-quote values containing `$`, spaces, or shell metacharacters. Do not
use `export $(cat .env | xargs)` or put shell `export` statements in this file.

For example, safe formatting is:

```dotenv
JWT_SECRET_KEY='generated-secret-value'
AUTH_USERS='username:scrypt:32768:8:1$salt$hash'
CORS_ORIGINS='http://YOUR_EC2_PUBLIC_IP'
PORT=5000
WEB_CONCURRENCY=2
GUNICORN_TIMEOUT=300
REDIS_HOST=127.0.0.1
REDIS_PORT=6379
REDIS_DB=0
DF_STORE_BACKEND=disk
DF_STORE_DIR='./df_store'
DF_CACHE_MAX_BYTES=536870912
```

The example hash above is illustrative only and will not authenticate. Do not
copy it as a real credential. For the standard nginx same-origin setup, CORS is
not used by browser requests; set `CORS_ORIGINS` to the exact public frontend
origin anyway if direct API access is used. An origin includes scheme and
hostname, and excludes `/api` and a trailing slash.

Create a user through the interactive helper. It prompts for and confirms the
password without placing it in command history, stores a Werkzeug scrypt hash,
and generates a JWT secret when absent or invalid:

```bash
cd ~/project_iDT_2/backend
./setup_user_password.sh idfcuser
```

For a second user, provide another username. For an existing username, use
`--reset` only when changing that account's password:

```bash
./setup_user_password.sh anotheruser
./setup_user_password.sh idfcuser --reset
```

The helper preserves other users and environment settings. If a previously
configured secret fails startup validation, do not reset the account password
by default. Check its validity without printing it:

```bash
set -a
source ./.env
set +a
if [ "${#JWT_SECRET_KEY}" -ge 32 ] && [ "$JWT_SECRET_KEY" != "change-this-secret-key" ] && [ "$JWT_SECRET_KEY" != "your-super-secret-key-change-in-production" ]; then
  echo 'JWT secret passes startup checks'
else
  echo 'JWT secret is missing, too short, or a template value'
fi
if [ -n "$AUTH_USERS" ]; then echo 'AUTH_USERS is present'; else echo 'AUTH_USERS is missing'; fi
```

If only the JWT secret is invalid, replace only that line with a fresh random
value, preserving the `AUTH_USERS` line. A new JWT secret invalidates existing
tokens, so users will need to log in again; it does not alter their passwords.

Before starting the server, verify the interpreter and packages:

```bash
cd ~/project_iDT_2/backend
venv/bin/python --version
venv/bin/python -m pip check
```

Python must report 3.10, 3.11, or 3.12 (3.12 recommended), and `pip check` should
report `No broken requirements found`.

## 6. Start and prove the backend before adding nginx

First run the backend in the foreground so startup errors are visible:

```bash
cd ~/project_iDT_2/backend
./start.sh
```

Wait until Gunicorn logs `Listening at: http://127.0.0.1:5000` and worker boot
messages. Leave it running and open a second SSH session:

```bash
curl --fail-with-body -i http://127.0.0.1:5000/api/health
```

Expected: HTTP 200 with JSON containing `"status":"healthy"`. Stop the manual
server with Ctrl+C before installing/running systemd. Never run the manual and
systemd servers on the same port simultaneously.

If manual startup fails, resolve it before configuring nginx. Typical messages:

- `backend/venv is missing`: run `./deploy.sh` as `ubuntu`.
- Unsupported venv Python: recreate the venv with Python 3.12 using the recovery
  procedure below; do not delete `.env`, uploads, or session datasets.
- `Configure JWT_SECRET_KEY...`: the value loaded from `.env` is missing, under
  32 characters, or equals a template value. Check the file the service uses:
  `~/project_iDT_2/backend/.env`. A value inherited in an interactive shell is
  not proof that `.env` contains it.
- Invalid `AUTH_USERS`: use the helper to add or reset the intended user, and
  ensure the complete space-separated entries are on one single-quoted line.
- Address already in use: inspect the listener; do not kill an arbitrary process.
- Redis connection failure: verify `redis-cli ping` and `.env` Redis settings.

Safe port/process check:

```bash
sudo ss -ltnp | grep ':5000' || echo 'No listener on port 5000'
ps -ef | grep '[g]unicorn'
```

## 7. Install and verify the systemd service

Install the repository template, then verify the three path settings before
starting it:

```bash
sudo cp ~/project_iDT_2/backend/systemd.service.example /etc/systemd/system/decision-tree-api.service
sudo nano /etc/systemd/system/decision-tree-api.service
```

For the assumed checkout, the relevant lines must be:

```ini
User=ubuntu
WorkingDirectory=/home/ubuntu/project_iDT_2/backend
ExecStart=/bin/bash /home/ubuntu/project_iDT_2/backend/start.sh
```

Do not add `EnvironmentFile=.env`; `start.sh` loads `.env` itself, including
quoted password hashes and inline comments. Do not add a `stop.sh` pre-start,
port-killing command, or shell parameter expansion to `ExecStart`.

Validate and start:

```bash
sudo systemd-analyze verify /etc/systemd/system/decision-tree-api.service
sudo systemctl daemon-reload
sudo systemctl enable decision-tree-api
sudo systemctl restart decision-tree-api
```

Give startup a moment, then test the endpoint and listener—not just the unit
state:

```bash
sleep 3
sudo systemctl status decision-tree-api --no-pager -l
sudo ss -ltnp | grep ':5000'
curl --fail-with-body -i http://127.0.0.1:5000/api/health
```

The listener should be `127.0.0.1:5000`; health should return HTTP 200. If the
listener is missing or health fails, do not proceed to nginx or browser login.
Get the actual startup error:

```bash
sudo journalctl -u decision-tree-api -n 100 --no-pager -l
```

For a restart loop, stop repeated restarts while diagnosing:

```bash
sudo systemctl stop decision-tree-api
sudo journalctl -u decision-tree-api -n 100 --no-pager -l
```

Check `.env` ownership/mode and systemd paths without printing secrets:

```bash
stat -c '%U:%G %a %n' ~/project_iDT_2/backend/.env
sudo systemctl cat decision-tree-api
```

The `.env` owner must be `ubuntu`, and its mode should be `600`. `start.sh`
validates the secret and user entries in a short Python process (`venv/bin/python
-`) before it replaces itself with Gunicorn. Seeing that process immediately
after `systemctl restart` can be transient; if it remains and no listener
appears, use the journal and run `./start.sh` manually to see the exact
validation error. Do not keep restarting without correcting that error.

## 8. Build the frontend and install nginx

The production browser API base defaults to `/api`. Do not set
`VITE_API_BASE_URL` to localhost or the private EC2 address in a public build.
Build from the frontend project:

```bash
cd ~/project_iDT_2/frontend/tree-forge-ui
npm ci
npm run build
test -s dist/index.html
```

Copy the build to nginx's document root. Keep source and the built app separate:

```bash
sudo mkdir -p /var/www/decision-tree
sudo cp -a dist/. /var/www/decision-tree/
sudo find /var/www/decision-tree -type d -exec chmod 755 {} +
sudo find /var/www/decision-tree -type f -exec chmod 644 {} +
```

Install and edit the nginx template:

```bash
sudo cp ~/project_iDT_2/backend/nginx.conf.example /etc/nginx/sites-available/decision-tree
sudo nano /etc/nginx/sites-available/decision-tree
```

Confirm `root /var/www/decision-tree`, the correct `server_name` (or `_` for
initial IP testing), and `proxy_pass http://127.0.0.1:5000;`. The `/api` route
in this Flask app includes the `/api` prefix, so the template's proxy target
must preserve it. The template disables nginx's request body size check and
uses 300-second proxy timeouts. Hosting limits, memory, disk space, and worker
timeouts can still constrain large files or long operations.

Enable the site without removing other configurations blindly:

```bash
sudo ln -sfn /etc/nginx/sites-available/decision-tree /etc/nginx/sites-enabled/decision-tree
sudo nginx -t
```

If `nginx -t` succeeds, enable/reload nginx:

```bash
sudo systemctl enable --now nginx
sudo systemctl reload nginx
```

Test nginx locally:

```bash
curl --fail-with-body -I http://127.0.0.1/
curl --fail-with-body -i http://127.0.0.1/api/health
```

Expected: frontend returns HTTP 200; proxied health returns HTTP 200 JSON.
Then open `http://YOUR_EC2_PUBLIC_IP/` from your browser and sign in. Since the
frontend calls `/api` on that same origin, CORS is not involved in this layout.

## 9. HTTPS and public hostname

For a stable public service, point a DNS name at the instance (prefer an Elastic
IP so the address survives stop/start), then configure `server_name` in nginx
and issue a TLS certificate. For Ubuntu with Certbot's nginx plugin:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d app.example.com
```

Verify renewal configuration and HTTPS from a browser. If the browser is served
from a separate origin (for example, a Render frontend), configure
`CORS_ORIGINS` in `backend/.env` to exactly that origin, including `https://` and
without a trailing slash, then restart the backend. Do not include `/api` in the
origin. For the deployed Render frontend this value would be
`https://idt-ui.onrender.com`; direct API requests also need correctly
configured TLS and a reachable API URL in the frontend build.

## 10. Smoke test the complete app

Do these checks after first install and after any backend or frontend release:

1. Backend health at `http://127.0.0.1:5000/api/health` returns 200.
2. Nginx health at `http://127.0.0.1/api/health` returns the same JSON.
3. Public frontend URL loads without a blank page or missing asset errors.
4. Login accepts the configured username/password.
5. Import a small CSV, select a target and datatypes, and build a tree.
6. Expand/collapse, save, and export a tree if those features are part of the
   release being checked.
7. Inspect browser developer tools for failed `/api` requests and inspect the
   backend journal for server errors.

Do not use `/api/health` alone as proof that login, Redis, disk storage, or tree
building works; it is a process health endpoint only.

## 11. Repeatable update from GitHub

Before pulling on an instance that has already been used, inspect local changes.
The recent deployment incident occurred because the EC2 checkout had local
changes to tracked deployment/source files, so `git pull` correctly aborted.
Never solve that with `git reset --hard`, `git clean`, or blind overwriting.

```bash
cd ~/project_iDT_2
git status --short --branch
git diff --stat
git diff -- backend/app.py backend/start.sh backend/deploy.sh backend/env.example
```

The following update procedure makes a recoverable patch and preserves
uncommitted/untracked files in a stash before a fast-forward pull. Confirm that
`.env` is ignored and backed up separately before proceeding:

```bash
git check-ignore -v backend/.env
cp -p backend/.env "$HOME/backend-env-before-update-$(date +%Y%m%d-%H%M%S).bak"
git diff > "$HOME/ec2-source-before-update-$(date +%Y%m%d-%H%M%S).patch"
git stash push -u -m "pre-deploy $(date +%Y-%m-%d-%H%M%S)"
git pull --ff-only origin main
git status --short --branch
git log -1 --oneline
```

`git stash push -u` does not include ignored files; the explicit `.env` backup
guards it even if ignore rules differ. Do not `stash pop` during deployment. If
local changes contain needed fixes, review the saved patch and reapply selected
changes deliberately on a branch after the release is healthy.

Deploy the backend only if backend files changed:

```bash
cd ~/project_iDT_2/backend
./deploy.sh
sudo systemctl restart decision-tree-api
```

Wait and verify the backend before proceeding:

```bash
sleep 3
sudo systemctl status decision-tree-api --no-pager -l
sudo ss -ltnp | grep ':5000'
curl --fail-with-body -i http://127.0.0.1:5000/api/health
```

If frontend files changed, rebuild and copy them:

```bash
cd ~/project_iDT_2/frontend/tree-forge-ui
npm ci
npm run build
test -s dist/index.html
sudo cp -a dist/. /var/www/decision-tree/
sudo nginx -t
sudo systemctl reload nginx
```

Then verify both routes, complete the browser smoke test, and record the
deployed commit:

```bash
cd ~/project_iDT_2
git rev-parse --short HEAD
curl --fail-with-body -I http://127.0.0.1/
curl --fail-with-body -i http://127.0.0.1/api/health
```

Do not run user setup during a normal update. `deploy.sh` preserves `.env`,
uploads, and `df_store`; restarting the app clears in-process caches but not
Redis session metadata or datasets. Database/session schema changes should be
reviewed before deploying because this app persists session state in Redis and
Parquet files.

## 12. Rollback

Record the prior Git commit before updating. To roll back source safely, check
out the prior commit in a dedicated rollback branch or use `git revert` through
the normal GitHub workflow; avoid destructive resets on a live instance. Then
rerun backend dependency setup if requirements changed, restart the API, rebuild
the frontend if it changed, and repeat all health checks. Keep a copy of the
prior frontend distribution under `/var/www` or create versioned releases if
frontend rollback must be immediate.

If a release changes `.env` format or data structures, rolling source back may
not reverse those changes. Preserve the environment backup and EBS snapshots.
Never roll back by restoring a stale `.env` over newer credentials without
understanding the impact; rotating `JWT_SECRET_KEY` invalidates issued tokens.

## 13. Persistent data, S3, and operations

The app's DataFrame store currently uses local disk (`DF_STORE_BACKEND=disk`);
do not set it to `s3`, which is not implemented for that store. S3 import/export
is separate. For S3, attach an EC2 IAM role with least-privilege bucket/prefix
permissions such as `s3:GetObject` and `s3:PutObject`; add KMS permissions if
objects use SSE-KMS. Remove static AWS credentials when using the role so they
do not override instance credentials. Set `AWS_REGION` to the bucket region.

Useful operations:

```bash
sudo systemctl status decision-tree-api --no-pager -l
sudo journalctl -u decision-tree-api -n 100 --no-pager -l
sudo journalctl -u decision-tree-api -f
sudo systemctl restart decision-tree-api
sudo systemctl status nginx --no-pager -l
sudo tail -n 100 /var/log/nginx/error.log
redis-cli ping
df -h
free -h
```

The session cleanup scheduler removes expired/orphaned Parquet datasets based
on configured session lifetime. Raw CSVs in `backend/uploads/` have a separate
lifecycle and need an explicit retention/cleanup policy. Monitor EBS capacity,
RAM, worker restarts, Redis availability, request duration, and disk permissions.

## 14. Troubleshooting by symptom

| Symptom | Check and action |
| --- | --- |
| `git pull` says local changes would be overwritten | Inspect `git status` and diffs; back up `.env` and source patch, stash intentionally, then use `git pull --ff-only`. Do not hard reset. |
| `Permission denied (publickey)` | Use the instance's actual private key, correct Ubuntu login, current public IP/DNS, and port 22 rule. A new key pair is not injected into an existing VM. |
| Unit active briefly, but curl says connection refused | Check listener and journal. `active` can be observed during startup; require a Gunicorn listener and health 200. |
| Restart loop; `Configure JWT_SECRET_KEY...` | `start.sh` reads `backend/.env`. Verify its JWT secret is at least 32 characters and not either template value; verify file path, owner, and Bash quoting. Preserve `AUTH_USERS` if rotating only the JWT secret. |
| Restart loop; invalid `AUTH_USERS` | Use the setup helper; make sure hashes and dollar signs are on one single-quoted line. Do not paste the hash into logs/chat. |
| `No module named ...` | Run `backend/deploy.sh` as `ubuntu`, then restart. Confirm `backend/venv/bin/python` is the interpreter used by the service. |
| pandas/numpy build failure or unsupported Python | Use Python 3.12; stop app, rename the old `venv` as a backup, rerun `deploy.sh`. Preserve `.env` and user data. |
| nginx 502 Bad Gateway on login/API | Backend is down or not listening at `127.0.0.1:5000`. Check journal, listener, and direct localhost health before nginx. |
| nginx 404/500 or blank frontend | Check nginx `root`, `dist` copy, permissions, `nginx -t`, and `/var/log/nginx/error.log`. Confirm `dist/index.html` exists. |
| Browser CORS failure | For same-origin nginx hosting, build uses `/api` and CORS is not needed. For separate origins, set exact `CORS_ORIGINS`, restart backend, and verify OPTIONS response. A 502/HTML response usually means backend/proxy failure rather than an allowlist typo. |
| Login gets 401 | Confirm username/password and that service uses the intended `.env`. Use the safe login diagnostic below; reset only the intended account if necessary. |
| Redis/session 503 or expired workspace | Check `redis-server`, `redis-cli ping`, Redis `.env` settings, `SESSION_TTL_SECONDS`, `df_store` existence/writability, and available EBS space. |
| Upload returns 413 | The app/nginx template has no configured size cap; inspect the hosting platform, other proxy, and browser/network path. Unbounded size does not remove RAM, disk, or processing-time limits. |
| S3 AccessDenied | Verify the EC2 role, bucket policy, object prefix, region, KMS policy, and that stale static keys are not overriding role credentials. |

To diagnose auth without printing the password, token, or hash, use the backend
helper if present in this checkout:

```bash
cd ~/project_iDT_2/backend
venv/bin/python scripts/check_login.py
```

If this script is absent in the deployed commit, verify the API's direct health
and login response with the UI, then inspect the backend journal carefully;
never print or share `.env`, JWTs, passwords, or stored hashes.

## 15. Recreate a compatible virtual environment

Only use this when the existing venv is incompatible or damaged. Stop the app
first and keep a timestamped backup:

```bash
sudo systemctl stop decision-tree-api
cd ~/project_iDT_2/backend
mv venv "venv-backup-$(date +%Y%m%d-%H%M%S)"
./deploy.sh
venv/bin/python --version
venv/bin/python -m pip check
sudo systemctl start decision-tree-api
```

Do not remove or recreate `.env`, `uploads/`, `df_store/`, Redis, or EBS data as
part of this repair. Complete the backend health gate again before serving the
frontend.

---

Never paste `.env`, passwords, JWT secrets, AWS keys, access tokens, or password
hashes into chat or issue trackers.
