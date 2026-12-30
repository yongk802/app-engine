# Deploying a public app-engine on a VPS

Deployed and verified on `srv123.provider.example` (2026-09-13; two remote players signed in with passwords, were matched by the server's queue and played a full match over the internet): the VPS name resolves,
the hosting provider publishes a **wildcard** for it at any depth
(`anything.play.srv123.provider.example` → the same address), the provider's domain (`provider.example` here) is on
the Public Suffix List (so the `srv…` name behaves like a domain of your own for
cookies and certificate rate limits), and ports 80/443 are already served by
**nginx for the AMP game panel** with a Let's Encrypt certificate for the base
name only. Port 8770 is not reachable from outside, which is how it should stay.

Nothing about DNS needs to change. The layout:

| Name | Serves |
|---|---|
| `srv123.provider.example` | AMP, untouched |
| `play.srv123.provider.example` | the app-engine launcher (`APP_ENGINE_PUBLIC_ORIGIN`) and the player API games connect to |
| `<app>.play.srv123.provider.example` | each app on its own origin (the default `subdomain` layout) |

## 1. Install

The repositories are private on GitHub, so the VPS clones from bare copies
pushed to it (`/home/deploy/git/*.git` already hosts `personal-apps`):

```bash
# on your machine
git -C ~/git/app-engine remote add vps root@203.0.113.10:/home/deploy/git/app-engine.git   # once (create the bare repo first: git init --bare)
git -C ~/git/app-engine push vps main
git -C ~/git/personal-apps push origin main            # origin is already the VPS bare repo

# as root on the VPS
apt-get install -y nodejs python3-venv
useradd --system --create-home --shell /usr/sbin/nologin appengine
sudo -u appengine -H bash -c '
  git config --global --add safe.directory /home/deploy/git/app-engine.git
  git config --global --add safe.directory /home/deploy/git/personal-apps.git
  cd ~ && git clone /home/deploy/git/app-engine.git && git clone /home/deploy/git/personal-apps.git
  cd app-engine && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pip install -e . uv
  cd ../personal-apps/cyberpunk-tcg && python3 scripts/import_cards.py && python3 scripts/import_printing_art.py'
ln -s /home/appengine/app-engine/.venv/bin/uv /usr/local/bin/uv   # Night City's backend starts with `uv run`
node --version   # Debian 13 ships 20.x
```

Run `pip` from the service user's home (`sudo -u appengine -H bash -c 'cd ~ && …'`):
an unreadable working directory such as `/root` breaks the editable install's
import hook with a misleading `PermissionError`.

`pip install -e .` provides `.venv/bin/app-engine-players`. Updating later is
`git push vps main` here and `sudo -u appengine git -C ~/app-engine pull && systemctl restart app-engine` there.

## 2. Run the engine as a service

`/etc/systemd/system/app-engine.service`:

```ini
[Unit]
Description=app-engine (public origin)
After=network.target

[Service]
User=appengine
WorkingDirectory=/home/appengine/app-engine
Environment=APP_ENGINE_APPS_DIR=/home/appengine/personal-apps
Environment=APP_ENGINE_STATE_DIR=/home/appengine/state
Environment=APP_ENGINE_PUBLIC_ORIGIN=https://play.srv123.provider.example
Environment=APP_ENGINE_PUBLIC_APPS=cyberpunk-tcg
Environment=APP_ENGINE_TRUST_PROXY=1
Environment=APP_ENGINE_HOST=127.0.0.1
Environment=APP_ENGINE_PORT=8770
# Optional: set this to the exact Atrium origin used by alert callbacks.
# Environment=APP_ENGINE_WEBHOOK_ALLOWED_ORIGINS=https://your-atrium-host.example
Environment=PYTHONUNBUFFERED=1
Environment=PATH=/usr/local/bin:/usr/bin:/bin
EnvironmentFile=/etc/app-engine.env
ExecStart=/home/appengine/app-engine/.venv/bin/python engine.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
```

The engine now refuses a non-loopback `APP_ENGINE_HOST` even when public-origin
mode is configured. Keep nginx on ports 80/443 as the only public listener.

Install the service hardening drop-in shipped with this repository. It removes
privilege escalation paths and access to host kernel controls while retaining
the local sockets and writable app/state directories needed by current apps:

```bash
install -D -m 0644 scripts/app-engine-hardening.conf \
  /etc/systemd/system/app-engine.service.d/30-hardening.conf
systemctl daemon-reload
systemd-analyze verify app-engine.service
systemctl restart app-engine
systemctl is-active --quiet app-engine
```

These service limits also apply to managed app commands. They do not separate
app commands from the engine's Unix user, credentials, or outbound network;
keep `APP_ENGINE_PROCESS_ISOLATION=audit` only for apps you trust until a
verified isolated runner is available.

`/etc/app-engine.env` (mode 600) holds the owner's secret so it never sits in a
world-readable unit file:

```bash
umask 077; printf 'APP_ENGINE_ADMIN_SECRET=%s\n' "$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')" > /etc/app-engine.env
systemctl daemon-reload && systemctl enable --now app-engine
journalctl -u app-engine -n 20     # the public origin line and any warnings
```

## 3. Front it with the nginx that is already there

Two steps, because the 443 block needs the certificate to exist: add the port-80
block, reload, run certbot, then add the 443 block. `/etc/nginx/conf.d/play.srv123.provider.example.conf`:

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name play.srv123.provider.example *.play.srv123.provider.example;
    location /.well-known/acme-challenge/ { root /var/www/html; }
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name play.srv123.provider.example *.play.srv123.provider.example;
    ssl_certificate /etc/letsencrypt/live/play.srv123.provider.example/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/play.srv123.provider.example/privkey.pem;
    include /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;

    client_max_body_size 2m;
    location / {
        proxy_pass http://127.0.0.1:8770;
        proxy_http_version 1.1;
        proxy_set_header Host $host;              # the engine routes apps by host name
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-App-Engine-MTLS-Proxy ""; # browser traffic cannot assert mTLS
        proxy_read_timeout 60s;
    }
}
```

Certificates: one certificate listing the launcher name and every app name
you host (HTTP-01, no DNS plugin; renewals are automatic through certbot's
timer). `APP_ENGINE_PUBLIC_APPS` and this list go together: when you host
another app, add it to both and re-run certbot with `--expand`:

```bash
certbot certonly --webroot -w /var/www/html --expand --cert-name play.srv123.provider.example \
  -d play.srv123.provider.example \
  -d cyberpunk-tcg.play.srv123.provider.example
nginx -t && systemctl reload nginx
```

A wildcard certificate (`*.play.srv123.provider.example`) would need the DNS-01
challenge, which requires control of the zone; the provider owns `provider.example`, so
per-name certificates are the right tool here. Should you later point a domain
of your own at the VPS, the same configuration works with your names, and a
DNS-01 wildcard becomes possible.

## 4. First sign-in and players

1. Sign in at `https://play.srv123.provider.example/admin` with the secret
   provisioned in the protected service environment. First-start logs no
   longer contain credentials. If an older installation printed a secret,
   rotate it in the service environment and restart under change control.
   Rotation revokes existing sessions. Open Night City Table once and
   approve its launch plan; that approval stands for players.
2. Invite players from the launcher's **Players** panel or
   `sudo -u appengine -H env APP_ENGINE_STATE_DIR=/home/appengine/state APP_ENGINE_PUBLIC_ORIGIN=https://play.srv123.provider.example /home/appengine/app-engine/.venv/bin/app-engine-players invite --username rook --apps cyberpunk-tcg`.
3. Players open the game on their own computers, pick the server's entry in the
   Table server panel (the game's `app.json` lists
   `https://play.srv123.provider.example`), sign in, and meet each other.

## Checks

```bash
curl -sI https://play.srv123.provider.example/ | head -1            # 303 → /admin
curl -s https://play.srv123.provider.example/api/engine              # {"name":"app-engine",...}
curl -s -X POST https://play.srv123.provider.example/api/players/sign-in \
  -H 'Content-Type: application/json' -d '{"username":"x","password":"y"}'   # 403 with an error body
```

The release checklist's public-origin section (`docs/release-testing.md`)
covers the full walk-through with two computers.
