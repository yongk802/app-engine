# App-engine security audit — 2026-11-04

App-engine reviewed across the same 13 layers as Atrium's vault
(`atrium/docs/vault-security-audit.md`) and the standalone Vault app
(`personal-apps/vault/SECURITY-AUDIT.md`). Every vault finding was checked here
and marked **fixed**, **not applicable** or **accepted**. Findings that only
app-engine has follow. A pen test with open-source tools closes the review.

## Threat model

App-engine runs in two modes:

- **Loopback (the default).** No sign-in. Being able to reach `127.0.0.1:8770`
  is the credential.
- **Public origin.** It runs behind a local TLS proxy. Every request needs an
  owner or player session. Apps run at `<id>.<host>`.

That changes which attackers matter, compared with Atrium's vault:

- **T1 — stolen disk or backup**: state files under `APP_ENGINE_STATE_DIR`.
- **T2 — hostile web page.** In loopback mode it is the main threat, because
  no cookie stands in its way. It can:
  - send simple cross-site requests;
  - frame app pages;
  - with **DNS rebinding**, point its own name at 127.0.0.1 and read
    responses as if they were same-origin.
- **T3 — another local user or process**: it can reach the port and read files
  that other users may read.
- **T4 — malicious app or store package**: its code runs in the app's origin.
  In public subdomain mode it is same-site with the launcher, so the browser
  sends it the shared session cookie.
- **T5 — script in the launcher's origin**: holds the owner capability
  (`x-app-engine-admin`).

## Findings carried over from the vault audits

| # | Vault finding | App-engine status | Why |
|---|---|---|---|
| 1 | `esc()` left quotes unescaped | Not applicable | The launcher builds its DOM with `createElement` and `textContent`. It has no `innerHTML` sinks and no inline handlers. |
| 2 | Method delete worked while locked | Not applicable | There is no vault. Owner mutations need both the session and the launcher capability (`_require_owner_action`). |
| 3 | No `Host` check (DNS rebinding) | **Fixed** | Unlike Atrium, loopback mode has no session, so this one applies in full. Before the fix, a rebound name could read `/api/local-ai/status`, `/api/local-ai/diagnostics` and `/state`, which hold hardware, OS, model and endpoint details, and could drive `/api/app-chat`. The new `LocalHostGate` answers 421 to any Host other than `127.0.0.1`, `::1`, `localhost`, `*.localhost` or a name in `APP_ENGINE_ALLOWED_HOSTS`. |
| 4 | Settings writable while locked | Not applicable | There is no lock. Local-AI settings need the launcher capability. |
| 5 | Audit readable while locked | Not applicable | `audit.log` is created `0600` and is never served. |
| 6 | Chunked-body parser | Not applicable | uvicorn parses the framing. Bodies are capped per route (state 100 KB, multiplayer `MULTIPLAYER_MAX_BODY`). |
| 7 | Unpinned dependencies | Accepted | `uv.lock` pins with hashes. `pip-audit` and `npm audit` report 0 known CVEs (2026-11-04). |
| 8 | Weak key generator | Not applicable | — |
| 9 | SQLite kept freed pages | Not applicable | The state is JSON files. |
| 10 | Racing first enrolment | Not applicable | `Accounts.save` writes atomically (temp file, `fsync`, `os.replace`, `0600`). |
| 11 | `frame-ancestors *` | **Fixed** | In loopback mode, app pages sent `frame-ancestors *`, so any web page could frame an app on `<id>.localhost` for clickjacking. Framing is now limited to `'self'` and launchers on loopback (`http(s)://127.0.0.1:*` and `localhost:*`; CSP cannot name an IPv6 literal), plus `APP_ENGINE_FRAME_ANCESTORS`. |
| 12 | Failed unlocks lock everyone out | Accepted | `SignInLimiter` counts per address. Reaching it already needs the public origin. |
| 13 | Python `bytes` copies of secrets | Accepted | Inherent to Python. |
| 14 | No CSP `script-src` | **Fixed** | The launcher carries the owner capability. It now sends a per-response nonce CSP: `script-src 'self' 'nonce-…'`, `script-src-attr 'none'`, `object-src 'none'`, `base-uri 'none'`, `form-action 'self'`. It also sends `Referrer-Policy: no-referrer` and `nosniff`. |
| 15 | Pins without hashes | Not applicable | See #7. |
| 16 | Per-launch proxy token | **Fixed earlier** | `2f74d05`: each managed launch gets `APP_PROXY_TOKEN`, so an app can refuse local programs that skip the engine. |

## Findings new to app-engine

| # | Finding | Status | Detail |
|---|---|---|---|
| A1 | Cross-site `text/plain` POST reached `/api/app-chat` | **Fixed** | `request.json()` parses any body, so a form post from any page drove the local model with no CORS preflight. The pen test reproduced this against the old build, which answered `data: {"type": "setup_required"}`. The route now requires `application/json`, refuses `Sec-Fetch-Site: cross-site` and rejects bodies that aren't objects. Before, a non-object body caused a 500. |
| A2 | Hosted app could post server chat as the player | **Fixed** | In subdomain mode the session cookie's domain covers every `<id>.<host>`. SameSite=Lax treats them as same-site, so an app's script could `POST /api/chat` with `text/plain` and the player's cookie. `/api/chat` POST now needs a JSON fetch. A cross-origin JSON fetch needs a CORS preflight, which the engine never grants. |
| A3 | State directory readable by other users | **Fixed** | `~/.config/app-engine/app-state` was `0755` with `0644` saves. Startup now creates it `0700` and strips the *other* bits from an existing tree. Group bits stay because the isolated Package Tracker broker traverses it by group (`6181223`). |
| A4 | `/api/local-ai/install-plan` answered in public mode | **Fixed** | It was the one local-AI route that didn't call `_deny_public_local_ai()`. |
| A5 | `/docs`, `/redoc`, `/openapi.json` published | **Fixed** | Nothing used them, and they handed out a full route map. |
| A6 | Re-invite leaves the player's old sessions and password live | **Fixed** | `regenerate_invite` now clears the player's password and every session before it mints the new code, so a re-invite locks out whoever held the old ones. (This row still said *Open* until the 2026-11-18 review.) |
| A7 | Orphaned Node room service can double-write `rooms.json` | **Fixed** | An engine killed without stopping its Node room service left the service running, and the next engine started a second one on the same directory; each kept its own rooms in memory and overwrote the other's moves. The host now gives the service a stdin pipe and `APP_ENGINE_MULTIPLAYER_EXIT_WITH_PARENT=1`, so it exits when the engine's end closes. Every service also claims its data directory with `service.lock` (pid, token, 10 s heartbeat), refuses to start beside a live holder and takes over one that is dead or 30 s stale. Tests: `app_engine/multiplayer/test/lock.test.mjs`, `tests/test_multiplayer_host.py`. |
| A8 | App commands run as host subprocesses | Accepted (tracked) | `docs/superpowers/specs/2026-10-22-production-security-design.md` slice 3. `APP_ENGINE_PROCESS_ISOLATION=audit`/`enforce` and the isolated runner are the path. |

Regression tests: `tests/test_host_gate.py` covers A1–A5, #3, #11 and #14.
`tests/test_public_origin.py::test_loopback_mode_is_unchanged` asserts the new
framing policy. Each test was checked to fail on `origin/main`.

## The 13 layers

### 1. Threat model and trust boundaries
**Boundaries:**
- the browser and the launcher, `127.0.0.1` or the public origin;
- the launcher and each app, on a separate origin `<id>.localhost` or
  `<id>.<host>`;
- the engine and managed app processes, with a per-launch proxy token;
- the engine and stores, over HTTPS with optional mTLS;
- the engine and Atrium, over the mTLS `/api/mcp` gateway.

`LoopbackListenerGate` refuses any non-loopback listener, including a direct
`uvicorn` import. **New:** `LocalHostGate` refuses any unknown Host (#3), and
`AppOriginGate` keeps launcher routes off app origins (R1 below).

### 2. Cryptographic primitives
- **Tokens:** `secrets.token_urlsafe(32)` for sessions, capabilities and
  invites.
- **Comparisons:** `hmac.compare_digest` and `secrets.compare_digest`
  throughout.
- **TLS:** handled by the proxy, with `OutboundTlsPolicy` for client
  certificates on exact origins only.

Nothing found.

### 3. Credential derivation
- **Passwords and admin secret:** PBKDF2-HMAC-SHA256, 200,000 rounds, a salt
  per record. The admin secret stayed a bare SHA-256 until the 2026-11-18
  review (R3 below), although this section had said otherwise.
- **Session and invite tokens:** stored only as SHA-256 digests, which suits
  256-bit random tokens.
- **Password minimum:** 8 characters.

### 4. Key and secret file handling
- `players.json`, `audit.log` and `chat` are written `0600` through `os.open`.
- `APP_ENGINE_MCP_PROXY_SECRET` must be at least 32 characters.
- At audit time, the admin secret was printed once to the journal. The
  current launcher suppresses it. Provision the owner secret through the
  protected service environment and rotate any previously logged value.
  Engine state retains only its hash.
- `gitleaks` scanned 161 commits and found no secrets.

### 5. Storage at rest
State is plain JSON: app saves, `stores.json`, `players.json` and the config.
**A3 fixed:** the tree is closed to other users. Plaintext saves are accepted:
they belong to apps, not to secrets.

### 6. Sessions and memory
**Owner and player sessions:**
- 90-day sliding expiry;
- at most 20 owner sessions and 10 per player;
- revoked on sign-out;
- cleared when a player is disabled.

**Capabilities:**
- App-state capabilities live only for the engine process. They reach the app
  only in the URL fragment and never in a query or a log.

### 7. Authentication, authorisation and rate limits
**Loopback mode:**
- address plus Host (#3);
- owner mutations need the launcher capability;
- app state needs the app origin plus its capability.

**Public mode:**
- `OwnerGate` on every path except sign-in, join and the bearer API;
- players see only the apps they were granted, and anything else answers 404;
- `APP_ENGINE_PUBLIC_APPS` limits what is hosted at all.

**Rate limits:**
- sign-in, per address;
- `/api/players/`, `/api/app-multiplayer/`, `/api/app-state/` and `/api/chat`,
  per subject or address (`APP_ENGINE_RATE_LIMIT`).

### 8. HTTP surface: CSRF, CORS, rebinding and binding
- **CSRF:**
  - JSON is required on cookie- or address-authenticated POSTs (A1, A2);
  - owner mutations need a custom header;
  - multiplayer refuses `Sec-Fetch-Site: cross-site`.
- **CORS:** only `/api/players/` (bearer, no credentials) sends `*`.
- **Rebinding:** fixed (#3).
- **Binding:** loopback only. A public origin outside `.localhost` must be HTTPS.

### 9. Input validation and parsing
- **App ids:** `^[a-z0-9][a-z0-9-]*$`.
- **Paths:** static paths resolve under the app root, with no `..` and no
  absolute paths.
- **Store ZIPs:**
  - no symlinks, encrypted or duplicate entries;
  - no entries whose names differ between the two ZIP name fields, and no
    `.git` or `.venv` folders;
  - size and file-count caps;
  - each entry checked against its declared size;
  - extracted only into a fresh staging folder;
  - SHA-256 checked against the listing.

**Pen test:** Wapiti's injection, traversal, SSRF, XXE, CRLF and exec modules
found nothing.

### 10. Browser: XSS, CSP, framing
- The launcher has a nonce CSP (#14) and `frame-ancestors 'none'`.
- Apps get `nosniff` and framing limited to the launcher (#11); since the
  2026-11-12 ZAP scan their pages also refuse plugins and a foreign `<base>`
  or form target, and proxied backends get the same defaults where they sent
  none (Z1, Z2).
- Apps run in iframes with their manifest `sandbox`, on their own origin.
- **Residual:** the store and studio pages have framing protection but no
  `script-src` policy.

### 11. Logging, audit and error leakage
- `Audit` records events without secrets, tokens or passwords.
- The Package Tracker mail resource paths are no longer logged (`2a60185`).
- **Residual:** `/api/local-ai/status` shows the Ollama binary path. Only local
  callers can reach it now (#3), so this is accepted.

### 12. Dependencies, packaging and deployment
- `uv.lock` pins with hashes.
- `pip-audit` and `npm audit` find 0 CVEs.
- bandit reports 2 medium findings, both accepted: the `exec` of the bundled
  `engine.py` in `__main__`, and `urlopen` on the configured Ollama endpoint,
  which `ConfigStore` limits to loopback.
- semgrep `p/python`, `p/javascript` and `p/secrets` report 0 findings.
- `tests/test_package.py::test_wheel_contains_importable_modules_and_standalone_assets`
  already fails on `origin/main`. That is a build-environment problem, not a
  security one.

### 13. Recovery, availability and operations
- Atomic JSON writes.
- An admin secret rotation signs every session out.
- Invites expire after 7 days.
- Player list and mail caps.
- Room services exit with their engine and lock their data directory (A7).
- **Tracked:** process isolation rollout (A8).

## Pen test (2026-11-04)

**Targets:**
- an isolated app-engine build on `127.0.0.1:8781` with temporary state and one
  static app;
- `origin/main` on `:8782` for before-and-after comparison;
- the live local Atrium on `:9900`, with non-intrusive checks only.

| Tool | What it does | App-engine result | Atrium result |
|---|---|---|---|
| Scripted probes (curl) | DNS rebinding, `text/plain` CSRF, framing | Before: rebound Host read `/api/local-ai/*` and `/state` (200), CSRF reached chat, `frame-ancestors *`. After: 421, 415, framing limited to loopback | — |
| [Wapiti 3.3.2](https://github.com/wapiti-scanner/wapiti) | Active DAST: SQLi, blind SQLi, XSS, exec, file, SSRF, XXE, CRLF, redirect | No injection or traversal findings. Header and plain-HTTP notes only (loopback by design) | not run against live |
| [Nuclei 3.11](https://github.com/projectdiscovery/nuclei) | Template scan, without `dos`, `fuzz`, `intrusive` or `bruteforce` | Info only. Flagged `/docs` and `/openapi.json` (now removed) and the missing launcher `script-src` (now added) | Info only. Main-page CSP keeps `script-src 'unsafe-inline'`. JARM "C2" matches are false positives on Python's TLS stack |
| [testssl.sh 3.2.4](https://github.com/testssl/testssl.sh) | TLS configuration | n/a (loopback HTTP; public mode uses the proxy's TLS) | TLS 1.2 and 1.3 only, forward secrecy, X25519MLKEM768, HSTS 1 year. **CBC suites still offered on TLS 1.2** (LUCKY13 "potentially"). The self-signed CA is expected because clients pin it |
| [OWASP ZAP](https://www.zaproxy.org/) | Spider plus active scan | Not run on 2026-11-04 (the Docker VM disk was full, and Homebrew disabled the cask for failing Gatekeeper). Run on 2026-11-12: three header findings, all fixed; see the section below | Not run |

### Recommendations for Atrium from this pen test
1. Drop the TLS 1.2 CBC suites from the server's `SSLContext`, keeping only
   ECDHE+AESGCM and ChaCha20.
2. Move the main page to a nonce CSP, as the vault page did (vault #14). An XSS
   slip there is the vault audit's T5 attacker.
3. Run ZAP's active scan against a throwaway Atrium instance, such as the
   `tests/conftest.py` server fixture, never the live one. To do that, first
   free Docker VM space, or use ZAP's cross-platform JAR.

## 2026-11-12 OWASP ZAP scan

ZAP's spider and active scan ran against an isolated instance. It reported
three header findings, each confirmed by hand: Z1 and Z3 are fixed, and Z2 is
tightened as far as arbitrary app content allows. The engine's own log from the
scan showed a fourth, Z4. Z5 and Z6 are the scan's remarks on the launcher's own policy.

| # | Finding | Status | Detail |
|---|---|---|---|
| Z1 | Session-proxy responses (`/api/app-engine/sessions/<id>/proxy/…`) carried only the backend's headers: no CSP, no framing protection, no `nosniff` | **Fixed** | The engine now adds a default only for a header the backend did not send. Every proxied response gets `X-Content-Type-Options: nosniff`. An HTML page with no `Content-Security-Policy` gets the app-page framing policy (`frame-ancestors`, as in #11). A header the backend sent passes through unchanged, so an app with its own strict policy keeps it. No `script-src` or `default-src` default: backends use inline scripts. The body still streams unbuffered. |
| Z2 | `/apps/<id>/…` pages sent a CSP holding only `frame-ancestors` | **Fixed in part** | The page is the app author's own file (or its backend's page with an injected same-origin `<base href>`), not an engine page, so inline scripts and styles are normal and a nonce or `script-src` policy would break apps. The policy is now `object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors …`. An `entry_point` backend page that sends no CSP gets the same policy (before, it got none); one that sends its own keeps it. **Residual:** `script-src`, `style-src`, `img-src` and `connect-src` stay unrestricted for app content, so ZAP still reports the missing fallback. The app's isolated origin and iframe `sandbox` are the boundary there. |
| Z3 | `/assistant-assets/panel.css` and `panel.js` lacked `nosniff` | **Fixed** | The `JsonNosniff` middleware only covered `application/json`. It is now `Nosniff` and adds the header to every response that lacks one: files, pages, errors, gate refusals and proxied responses. |
| Z4 | The scan's malformed requests produced 500s with a traceback in the log: a non-JSON body to `/apps/<id>/open` or `/preview`, a proxied path holding a NUL (`%00`), a proxied backend that was gone, and a backend that dropped the connection mid-body | **Fixed** | These are refusals, not crashes: 400 for the body and the path (`invalid_request_target`), 502 for a backend that does not answer (`upstream_unavailable`), and a response that simply ends when the backend hangs up. Nothing was exposed (the client saw a bare 500), but an unhandled exception is a bug. |
| Z5 | The launcher's policy allowed any inline style (`style-src 'self' 'unsafe-inline'`) | **Fixed** | The launcher's one inline stylesheet now carries the response nonce, like its script, and the policy is `style-src 'self' 'nonce-…'; style-src-attr 'none'`. The one `style=` attribute in the markup became a class. Scripts still style elements through the DOM, which the policy does not restrict. The store and studio pages got the same policy in 0.3.2; the store page's three `style=` attributes became classes. |
| Z6 | The launcher's `img-src`, `connect-src` and `frame-src` allow any `http:` or `https:` origin | **Accepted** | App frames and screenshots live on each app's own origin, the assistant frame and the players' server are addresses the owner sets, so the list is not fixed. Narrowing it means building the policy per response from that configuration. With scripts and styles nonce-locked and no HTML sink in the page, the wildcards only matter after another bug. |

Regression tests: `tests/test_security_headers.py`, `tests/test_bad_requests.py`.

## 2026-11-18 code and deployment review

A read of the routes, the gates and the deployment files, with each finding
confirmed by curl against throwaway instances (loopback, and a public rehearsal
at `play.localhost`). The review started from 0.3.4; two of its findings were
closed the same day by #18, and this table says which.

| # | Finding | Status | Detail |
|---|---|---|---|
| R1 | Launcher routes answered on app origins, which reopened A2 | **Fixed** | A2 relied on a cross-origin JSON fetch needing a preflight. But every origin reaches the same engine and the session cookie covers each `<id>.<host>`, so a hosted app's script could call `/api/chat`, `/admin/players`, `/api/apps/rejected` or `/sign-out` on its *own* origin, same-origin, with the visitor's session. #18 closed those route by route (`_require_launcher_host`). What stayed open was local: an app on `<id>.localhost` read `/api/local-ai/diagnostics`, the install plan and the speech status, and a route added later would be open until someone remembered the check. `AppOriginGate` now answers 403 to any route outside the app surface when the Host is not the launcher's: app files, app state, the room service, session content, `/state`, `/api/app-chat`, `/api/local-ai/status` (chat panels poll it), the bearer-only `/api/players/` API and the sign-in pages. The `same` layout has one origin and is not helped, as its startup warning already says. |
| R2 | `testserver` was a local name and a launcher host in production | **Fixed** | The Host gate (#3) and `_is_launcher_host` accepted the test client's name. A bare name is not reserved: on a hostile network it can resolve to an attacker, be rebound to 127.0.0.1, and then read the launcher page with its owner capability as the same origin. It is now accepted only with `APP_ENGINE_TESTING=1`, which `tests/conftest.py` sets. |
| R3 | The admin secret was stored as a bare SHA-256 | **Fixed in #18** | A minted secret has 192 random bits and was safe either way; a chosen `APP_ENGINE_ADMIN_SECRET` could be searched offline from a stolen `players.json` (T1). `admin_credentials.py` now stores it stretched and salted, and an old record is upgraded on the next successful check without signing anyone out. |

**Noted, not changed:**
- The sign-in limiter counts per exact address, so an IPv6 client can rotate
  within its own prefix, and there is no per-username count.
- Public mode does not check the Host name itself (nginx `server_name` does).
- `scripts/app-engine-hardening.conf` uses `ProtectSystem=full`, so the
  engine's own code stays writable by the user that also runs app commands (A8).

Regression tests: `tests/test_origin_gate.py`. The local app-origin test and
the `testserver` test were checked to fail on `302b3d4`.
