# Authenticated launcher checks

Public identity discovery, sign-in, navigating within the launcher,
opening an isolated app, persisting a save and signing out are separate
operations. The [browser identity trials](http3-packaged-lab.md#public-chain-browser-checks)
verify discovery. They cannot establish any of the other operations.
The Go profile remains disabled by default.

## Existing conventional workflow

The unmodified [launcher workflow](../../browser_tests/test_launcher_flow.py)
at `e9502dd0d6167bb3336f3373a328b7415c17e69c` passed **seven
tests on each path** on macOS 26.5.1 ARM64. The
[direct path](../../benchmarks/results/2026-12-30-readiness/launcher-ci-direct-e9502dd.json)
and [ASGI adapter](../../benchmarks/results/2026-12-30-readiness/launcher-ci-adapter-e9502dd.json)
used the same locked Playwright 1.63.0 Chromium revision 1243 and
CPython 3.12.15. These local HTTP tests include real launch and
save operations across app-engine restarts. The static and managed
post-restart captures reviewed on the two paths both showed the
updated note and the Loaded indicator. Each run produced nine private
captures. The workflow also checks app host separation, the owner
chat boundary, multiplayer approval and a legacy backend.

Reproduce using a clean checkout of the stated revision with cached
dependencies and the matching headless Chromium. Give each run a new,
private scratch directory. Keep screenshots and traces local.

```bash
set -euo pipefail
umask 077
export UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never
export UV_PROJECT_ENVIRONMENT="$scratch/venv"
uv sync --offline --frozen --all-groups --no-install-project --python 3.12.15
for adapter in 0 1; do
    base=$(mktemp -d "$scratch/launcher-XXXXXXXX")
    APP_ENGINE_ASGI_ADAPTER="$adapter" "$UV_PROJECT_ENVIRONMENT/bin/python" -B \
        -m pytest browser_tests/ --timeout=90 -q --tb=short --basetemp="$base/cases"
done
```

Use the prepared cache only. The fixture restricts the browser to
the test origin and owned subdomains on one port. Neither local run
stands in for the full platform matrix or a public-chain H3 application.

## Conventional sign-out failure

The [separate launcher experiment](../superpowers/specs/2026-12-31-http3-launcher.md)
kept the same subdomain layout and restricted the public certificate to
the launcher host inside a networkless Linux ARM64 container. The
[initial attempt](../../benchmarks/results/2026-12-30-readiness/launcher-e9502dd-timeout.json)
failed before Go started. The owner signed in, the H2 launcher and
catalog both returned 200, two app buttons appeared, but Chromium
never reached the sign-in page after sign-out. A [diagnostic repeat](../../benchmarks/results/2026-12-30-readiness/launcher-e9502dd-signout.json)
recorded HTTP 403 on submission and a retained session cookie. Both
attempts stopped on that failure, removed the guest normally and
granted no credit to later modes. The initial driver was
`49e670336cdc5379f1ac7a80d3f440d4c46c6efc` and the repeat used
`28fd7363f67f948cf3635aa603d30be3c0b03a2a` to record only the response
class, status and cookie presence. Both results remain on the original
review package.

## Preserve the origin check and correct the client

The browser sent `Origin: null` on the launcher's sign-out form
while the launcher page enforced `Referrer-Policy: no-referrer`.
The [Fetch standard's Origin algorithm](https://fetch.spec.whatwg.org/#append-a-request-origin-header)
explains this behavior. The protected server route correctly refused
the request. Leave that route and the document policy in place.
At `643ceed115afacfc06f439b9bdfb86cd14c851b2`, the
[launcher](../../launcher.html) submits once using same-origin fetch
with an empty referrer and a request-specific same-origin policy.
It confirms the successful redirect to the expected sign-in URL
before navigating. On refusal it keeps the authenticated view, shows
an error and leaves any retry to the user. No credential is put in
a URL.

Both [direct](../../benchmarks/results/2026-12-30-readiness/launcher-ci-direct-643ceed.json)
and [adapter](../../benchmarks/results/2026-12-30-readiness/launcher-ci-adapter-643ceed.json)
runs at that revision passed all nine browser cases using the same
interpreter, dependency lock and browser binary. The two new role
checks observed the exact launcher origin, no Referer, a 303 redirect,
no session cookie afterwards and a 401 on a new catalog request.
One owner case also checks the UI during a deliberate 403. A fresh
screenshot showed the empty owner sign-in form after sign-out.

The [rebuilt package](../../benchmarks/results/2026-12-30-readiness/package-643ceed.json)
uses the same Go 1.27.5 compiler, dependency pins and standard quic-go
version. Both wheel builds matched. The
[default-browser repeat](../../benchmarks/results/2026-12-30-readiness/public-browser-643ceed-replay-observations.json)
preserved the same H2 and H3 identity observations. A
[separate authenticated trial](../../benchmarks/results/2026-12-30-readiness/launcher-643ceed.json)
verified the following on Chromium 156.0.8078.159.

| Listener | Owner document and catalog | Player document and catalog | Session outcome |
| --- | --- | --- | --- |
| Conventional nginx | H2, H2 | H2, H2 | Fresh sign-ins, successful sign-outs and 401 on next catalog request |
| Go with H3 and advertisement | H3, H3 | H3, H3 | Fresh sign-ins, both sessions retained |
| Go TCP only, UDP port free | H2, H2 | H2, H2 | Existing authenticated contexts, successful sign-outs and 401 on next catalog request |

Every checked document and catalog returned 200. Each H3 capture
showed the expected visible apps. The owner saw Browser Notes and
Owner Only. The player saw Browser Notes alone. The test verified
subdomain assignments without visiting them. The existing certificate
does not cover the app subdomains. No origin or trust restriction was
relaxed for this trial. It cannot establish an H3 iframe, Firefox
launcher behavior, a routed UDP interruption or a complete release
rollback. It cannot clear the failure on `e9502dd`.

## Reproduce the HTTPS trial

Use the pinned package and the same read-only [networkless container
recipe](http3-packaged-lab.md#reproduce-the-default-profile-checks).
Use a separate clean harness checkout at
`231e5638dd03d4e871ffb891928edf12610b0140`. Mount just the
[launcher harness](../../scripts/http3_launcher_replay.py) as the
additional read-only file below, before the image argument. Keep the
recipe's certificate pair, package, executable, host mappings,
resource controls, working directory and environment. Replace the image
command and arguments as shown. Redirect stdout to a new owner-only file
in a private temporary directory.

```bash
# Additional docker run option
--mount "type=bind,src=$harness/scripts/http3_launcher_replay.py,dst=/probe.py,readonly"
# Image and command
"$image" /opt/deployment-python/bin/python -I -B /probe.py "$lab_host"
```

Use the same command with each matching historical driver for the two
earlier cases. Require a normal exit, six ordered outcomes and verified
guest removal for success. Preserve failures. The JSON envelope contains
`observations` and temporary app list captures. Inspect the pictures in
private and retain only the observation, capture hashes, exit status,
teardown and input hashes. Use
`.venv/bin/python -B -m pytest -q tests/test_http3_packaged_evidence.py tests/test_http3_launcher_replay.py`
for the offline replay. Run the real Chromium suite separately from
the asynchronous Python tests. A combined invocation during diagnosis
left the synchronous Playwright loop running when one asyncio test
started. Separate processes passed the two role tests and all 122
selected launcher, origin, session and response-header tests.

The [development record](../../benchmarks/results/2026-12-30-readiness/launcher-development-643ceed.json)
retains only check counts, log digests and bounded diagnostic fields.
These earlier working-copy tests are distinct from the clean package
and versioned browser results. The first run saw the null origin on
both sign-out requests. The combined run had one event-loop conflict
and 123 passes. The browser and asynchronous tests succeeded in
separate processes. Temporary browser accounts, traces and profiles
were removed after verification. The updated browser fixture skips
Playwright traces for public-mode sign-ins and keeps the denial check
separate from a normal sign-out.
