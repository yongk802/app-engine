# Standalone transport package and rollback rehearsal

Go and advertisement stay off by default. The operator chooses each experiment
in a private lab. No change to a running service, production switch or release
approval follows from a successful trial. For the TLS profile and emergency
return to the incumbent path see [lab controls](http3-go-lab.md).

## Evidence from 30 December 2026

[Recorded results](../../benchmarks/results/2026-12-30-readiness/) include
the source revision, input hashes, tool versions, installation and native
library inventory, switch timeline and failed attempts. [The offline test](../../tests/test_http3_packaged_evidence.py)
pins each file and checks the full successful switch record against the
independently staged inputs.

| Standalone source | Compiler | macOS ARM64 installed launchers | Six-mode macOS rehearsal |
|---|---|---|---|
| `04606fe` | Go 1.27.2 | PASS | FAIL during restored managed application audit, also on three diagnostic attempts |
| `773840f` | Go 1.27.2 | PASS | PASS, 3.664 s to restored and authorized |
| `e691a0d` | Go 1.27.5 | PASS | PASS, 3.450 s to restored and authorized |

On the first revision nginx warned six times about duplicate upstream Date and
Server fields across three managed GETs. Its warnings contained a synthetic
session path. No raw warnings or session paths are published. The
[standalone metadata change](../superpowers/specs/2026-12-30-proxy-singletons.md)
lets Uvicorn emit its own singleton fields. Hosts that import `engine.app`
directly must supply the wire Date. The shared router keeps its previous
default. The rehearsal still rejects a session path in diagnostics and now
checks the managed response fields on the wire.

The patch upgrade kept quic-go v0.67.0, the dependency checksums and the
Python wheel digest unchanged from `773840f`. All four edge binary digests
changed. All 80 Go tests passed on Darwin ARM64, with no skips. Both versions
built CGO-disabled edges for Darwin ARM64, Linux ARM64, Linux amd64 and
Windows amd64. A cross-build proves only compilation and binary metadata.
The first offline Linux ARM64 switch at `e691a0d` failed on the default
path during release. Two instrumented attempts reproduced the missing final
lifecycle observation. These attempts earn no credit.

In each successful installation the two independent wheel builds matched.
The isolated environment contained 21 distributions. The verifier checked
the distribution records and matched 107 installed application files to the
source. The console entry point and `python -I -B -m app_engine` each served the
launcher, identity and the same 1 MiB payload over conventional HTTP/1.1
and, under explicit strict opt-in, HTTPS 1.1, H2 and H3. Edge observations
confirmed the protocol on each request. The strict client saw TLS 1.3 with
X25519MLKEM768 and a classical EC certificate. This tests hybrid key
establishment. Certificate authentication remains classical.

The separate staged-source switch uses the default path, a deliberately busy
UDP port, TCP only, H3 without advertising, advertised H3, and rollback at the
same authority. It checks active drain (24 events, 197462 bytes), saved state,
ordinary legacy and managed apps, grants, child release, fallback of a cached
client, Alt-Svc clearing and fresh traffic. Budgets remain 5 s for stopped,
10 s per retirement and 120 s from trigger to the restored authorization
check. The two successful elapsed times are single observations. They do
not establish a performance difference or a public browser result.

## Reproduce on Apple Silicon

Use an unprivileged clean checkout at the indicated revision with a private
temporary directory outside the checkout. Use a prepared CPython 3.15.2
environment (`SERVER_315`) with OpenSSL 4.1, setuptools 84.2.1, wheel 0.48.0,
pip 26.3 and packaging 26.3. The host also needs uv 0.13.1, nginx 1.31.7,
curl 8.23.0 with HTTP/3 and the offline Go and uv caches. Verify the selected
[Go distribution](https://go.dev/dl/) first. The macOS ARM64 1.27.5 archive
SHA-256 is `fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0`.
Use the historical compiler only for its archived source in isolation.

```sh
set -eu
umask 077
export PATH="$HOME/sdk/go1.27.5/bin:/opt/homebrew/opt/curl/bin:/opt/homebrew/opt/openssl@4/bin:/opt/homebrew/bin:$PATH"
export GOMAXPROCS=1 GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off
export UV_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
work=$(mktemp -d)
out=$work/stage
curl=/opt/homebrew/opt/curl/bin/curl
py=$SERVER_315/bin/python
"$py" -B scripts/stage_http3_artifacts.py --output "$out" --curl "$curl" > "$work/package.json"
sum=$(shasum -a 256 "$work/package.json" | cut -c1-64)
"$py" -B scripts/verify_installed_transport.py --root "$out" --proof "$work/package.json" \
  --sha256 "$sum" --curl "$curl" > "$work/installed.json"
"$out/env/bin/python" -B "$out/source/scripts/verify_transport_switch.py" \
  --source "$out/source" --edge "$out/darwin-arm64" --manifest "$out/manifest.json" \
  --curl "$curl" > "$work/switch.json"
```

Check each exit status and JSON status. Keep the private directory under the
operator's control. Retain only reviewed receipts and their digests. An earlier
offline pip-only trial lacked cached binaries for cffi and pydantic-core.
The reproducible installer uses an offline locked uv sync without the project,
then the verified wheel with dependencies disabled, `uv pip check` and file
verification. Use the installed launchers to locate packaged data. A direct
`import engine` from an unrelated directory failed that preliminary check.

Run `python -m pytest -q tests/test_http3_packaged_evidence.py` in the project
test environment for offline replay. Reproduction uses a fresh work directory
and produces new time and environment hashes. Never replace the recorded runs.
