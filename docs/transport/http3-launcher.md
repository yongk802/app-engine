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
