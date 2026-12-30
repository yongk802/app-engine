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
| `de585eb` | Go 1.27.5 | PASS | PASS, 3.416 s to restored and authorized |
| `e9502dd` | Go 1.27.5 | PASS | PASS, 3.493 s to restored and authorized |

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

At `de585eb` the application submitted the terminal snapshot and awaited the
bounded writer before acknowledging shutdown. On Linux the original order
could let Uvicorn exit first. On the same Linux ARM64 container the retest
drained in 1.371 s and restored authorization in 2.892 s. At
`e9502dd0d6167bb3336f3373a328b7415c17e69c` the integrated
package repeated this in **1.343 s and 2.810 s**. All six modes passed in
both retests. The logs remain best effort, and a terminal snapshot alone
does not prove that the server observed the acknowledgement.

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
check. The successful elapsed times are single observations. They do
not establish a performance difference or a public browser result.

## Integrated checks at e9502dd

The Mac and Linux policy tests used the exact edge digests recorded by
package staging. The Linux container was unprivileged, with a read-only
root, ephemeral workspace and loopback only. The two pinned images,
Linux ARM64 Go archive digest and tool versions are in the results.
These tests do not establish native Linux amd64 or Windows operation.

| Test | Observed result |
|---|---|
| [Mac legacy](../../benchmarks/results/2026-12-30-readiness/legacy-e9502dd.json) | 39 conventional requests and 32 each over strict H1.1, H2 and H3. All four modes preserved the two roles, separate saves, managed upload checks and denial decisions. Each Go generation added one private readiness request. Prior session after restart returned 404. The fixture refused WebSocket upgrade with 400. |
| [Mac active drain](../../benchmarks/results/2026-12-30-readiness/drain-macos-e9502dd.json) | Direct, ASGI, Go H1.1, H2 and H3 passed all byte, EOF, shutdown and reclamation checks. Maximum observed drain 1.497 s. |
| [Mac policy](../../benchmarks/results/2026-12-30-readiness/policy-e9502dd.json) and [Linux policy](../../benchmarks/results/2026-12-30-readiness/linux-policy-e9502dd.json) | Both strict browser-facing hops used TLS 1.3 with X25519MLKEM768. The Go probe saw ALPN h3. X25519-only TCP and QUIC offers caused zero dispatches. With UDP unavailable, fresh and primed clients attempted UDP and recovered over verified H2. |
| [Mac provider](../../benchmarks/results/2026-12-30-readiness/provider-e9502dd.json) and [Linux provider](../../benchmarks/results/2026-12-30-readiness/linux-provider-e9502dd.json) | Maintained provider tests processed zero simulated early packets on QUIC v1 and v2. Idle release followed by reconnect returned 200. Migration and reconnect fixture recorded 8 requests, 3 denials, one effect and zero remaining active connections, exchanges or busy response buffers. |

The [earlier role split](http3-private-policy.md) is unchanged. The MCP
machine front door accepted a client certificate with classical X25519.
Its private gateway hop used hybrid mTLS in strict mode. Both strict private
contexts rejected a classical-only offer in socket-pair tests. Private
HTTP was 1.1 without negotiated ALPN, including all 96 paired Mac legacy
requests. The public-chain browser and sustained-load series use their
own pinned revisions. They cannot certify these upgraded binaries.

## Isolated Linux ARM64 guest

The [guest receipt](../../benchmarks/results/2026-12-30-readiness/guest-switch-e9502dd.json)
uses the same e9502dd package, client binaries, nginx hash and inputs
as the [container control](../../benchmarks/results/2026-12-30-readiness/linux-switch-e9502dd.json).
The VM ran Linux 6.18.60-0-virt with four vCPUs, two read-only disks,
no host shares and no network device. The workload ran as UID 65534
with a private temporary filesystem. The six cases covered ordinary
HTTP, TCP-only, unadvertised HTTP/3, advertised HTTP/3, an occupied
port and restoration of the prior path. Active drain took 1.376 s.
The authorized conventional response arrived 2.846 s after the rollback
trigger. The measured VM startup and entire run are separate intervals.

Use the [guest procedure](../superpowers/specs/2026-12-30-linux-guest-switch.md)
at the same revision and the CPython 3.15.2 environment. Use the package
digest above and container control digest
`47fe519a975995378a0a900a3e6c81a5f565ac59021872d32737ce94def9de27`.
This run verifies the guest on Apple Silicon. Native Linux deployment
and cross-machine reachability remain unverified.

## Conventional Python versions

All five conventional environments passed the loopback probe and 219
focused checks each on macOS 26.5.1 ARM64. Each used the same source
`e9502dd0d6167bb3336f3373a328b7415c17e69c`, uv.lock and ten test files.
The suite covered startup, ASGI, the consumer, manifest versions, MCP
and lab routing. These local checks provide no Intel macOS, Windows,
Linux CI, browser or strict hybrid TLS credit. CPython 3.13.14 was an
additional installed version. The other four versions match the CI matrix.

| Python | FastAPI | Starlette | OpenSSL | Warnings |
| --- | --- | --- | --- | ---: |
| [3.10.22](../../benchmarks/results/2026-12-30-readiness/conventional-mac-3.10.22-e9502dd.json) | 0.162.5 | 1.7.0 | 3.5.9 | 1 |
| [3.11.17](../../benchmarks/results/2026-12-30-readiness/conventional-mac-3.11.17-e9502dd.json) | 0.163.2 | 1.10.0 | 3.5.9 | 1 |
| [3.12.15](../../benchmarks/results/2026-12-30-readiness/conventional-mac-3.12.15-e9502dd.json) | 0.163.2 | 1.10.0 | 3.5.9 | 1 |
| [3.13.14](../../benchmarks/results/2026-12-30-readiness/conventional-mac-3.13.14-e9502dd.json) | 0.163.2 | 1.10.0 | 3.5.7 | 17 |
| [3.13.16](../../benchmarks/results/2026-12-30-readiness/conventional-mac-3.13.16-e9502dd.json) | 0.163.2 | 1.10.0 | 3.5.9 | 17 |

Every run emitted a Starlette deprecation warning. Python 3.13 also
reported 16 deprecation warnings. The table preserves the patch versions
and does not combine their test counts into a coverage claim. From the
clean checkout, use a new private environment for each version. Keep
the Go 1.27.5 SDK on PATH and supply `version` from the table.

```bash
export UV_PROJECT_ENVIRONMENT="$work/py-$version"
uv sync --python "$version" --locked --no-build --no-install-project --no-config
py="$UV_PROJECT_ENVIRONMENT/bin/python"
"$py" -B scripts/ci-loopback-probe.py
"$py" -B -m pytest -q -p no:cacheprovider -o asyncio_default_fixture_loop_scope=function \
  --timeout=45 --tb=short tests/test_startup.py tests/test_transport_asgi.py \
  tests/test_transport_consumer.py tests/test_manifest{,_v2,_v3}.py \
  tests/test_mcp_{batch_stream,scopes,capabilities}.py tests/test_http3_lab_asgi.py
```

Each receipt records the command, resolved package versions, output
digest, loopback exit and warning count. Replay the recorded version and
guest assertions with `python -m pytest -q tests/test_staged_transport_platforms.py`.

## Linux ARM64 wheel

The [ARM64 installation](../../benchmarks/results/2026-12-30-readiness/linux-wheel-e9502dd.json)
ran both the console command and `python -m app_engine` outside the source
tree in a fresh environment on the pinned Debian container. The guest
verified 107 installed files and the 21 distributions before and after
the run. It installed the same universal wheel as the Mac. The installer
copied the 20 dependencies from the image with their file hashes checked,
omitting 527 generated bytecode entries. It verified the five
distribution-owned helper commands by exact owner and path.

Both default starts used TCP only. Both strict starts served the engine
identity, launcher and byte-verified 1 MiB fixture over H1.1, H2 and H3.
Each observed TLS 1.3, X25519MLKEM768 and classical EC authentication.
The maximum cleanup interval was 240 ms rounded up. Both private
containers exited and all four modes reported zero active runtime work.
These results cover a private container on Apple Silicon.

Reproduce at `dcf1f543ee04e0a0164009eb72c24fbc5c7cc648`
with the [verified package](../../benchmarks/results/2026-12-30-readiness/package-e9502dd.json),
the local client and Debian image digests in the result, and the CLI
environment used below. Keep the receipt outside the checkout in a new
private file. No package index or mounted developer checkout is needed.

```sh
umask 077
set -C
"$py" -B scripts/run_linux_wheel.py --root "$pkg" --proof "$proof" \
    --sha256 c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc \
    > "$work/linux-wheel.json"
```

Require `status=PASS`, `stage=complete` and `teardown=absent`.
The [focused tests](../../benchmarks/results/2026-12-30-readiness/linux-wheel-tests-dcf1f54.json)
verify installation and receipt handling separately from the live run.

## Linux x86-64 under emulation

The [provider-only check](../../benchmarks/results/2026-12-30-readiness/amd-provider-e9502dd.json)
used the Linux amd64 binary from the same e9502dd package with the
[pinned Debian image and isolated runner](../superpowers/specs/2026-12-30-http3-amd-provider.md).
The runner at `1b882c086b15fe28bf824b8382b4e64c7e974527` verified all
three profiles and confirmed the disposable container was removed. The
[initial preflight](../../benchmarks/results/2026-12-30-readiness/amd-provider-preflight-dd7cccc.json)
stopped before container creation because Docker omitted the optional
Volumes field. The [retest](../../benchmarks/results/2026-12-30-readiness/amd-provider-tests-1b882c0.json)
still rejects images declaring volumes.

In the strict profile, OpenSSL verified X25519MLKEM768 over TCP and QUIC v1.
The edge refused classical-only TCP and TLS 1.2. The private MCP listener
accepted hybrid key exchange and refused classical-only offers. Debian
curl received HTTP 200 on H1.1 and H2. The three supported MCP versions used
H1.1 with client authentication and the scoped role. CPython 3.13 refused
strict mode before binding. The provisioned 3.15.2 environment supplied
the required group API. These are provider observations under emulation,
with no HTTP/3 application response, browser, performance or native
x86-64 release credit.

### Installed launchers on an emulated server

The separate [wheel harness](../../scripts/run_linux_wheel.py) at
`d3c9748c57c99f0c7d5e640a413cb3358018d21a` checks the pinned x86-64
server image, the wheel and edge hashes, and the ARM64 client loader,
binary and libraries from the verified ARM64 switch. The server runs
without networking outside loopback. The same client checks HTTP/1.1,
HTTP/2 and HTTP/3 for each strict launch. Each ordinary launch must
leave UDP available. Use the same clean package inputs and the pinned
image pair in the local Docker cache. No host paths are mounted.

```sh
nice -n18 "$py" -B scripts/run_linux_wheel.py --emulated-amd64 \
  --root "$pkg" --proof "$proof" --sha256 "$sum" > "$work/emulated-wheel.json"
```

The [196 offline checks](../../benchmarks/results/2026-12-30-readiness/linux-wheel-emulated-tests-d3c9748.json)
include mismatched client and server roles, image and file identity,
deadline checks and teardown. Require a separate guest receipt for the
actual negotiation. This arrangement cannot establish native x86-64
operation, browser behavior or performance.

The [live emulated run](../../benchmarks/results/2026-12-30-readiness/emulated-wheel-e9502dd.json)
completed all four launches. Both ordinary starts left UDP free. Each
strict launch recorded three verified requests on each of HTTP/1.1,
HTTP/2 and HTTP/3, including the 1 MiB fixture. The x86-64 server
and the ARM64 client ran in one isolated network namespace. The client
used ngtcp2 1.22.1 and nghttp3 1.13.1. The longest cleanup took
461.3 ms. The container was absent at teardown.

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

For the integrated checks, keep the same clean checkout, work directory and
variables. Prepare the same two pinned local Linux images without pulls
and set `archive` to the verified official Linux ARM64 Go 1.27.5 tarball.
The host scripts require the local Docker Unix socket. No host directories
or sockets are mounted into the container. Keep stderr private.

```sh
export CGO_ENABLED=0
edge=$out/darwin-arm64
probe=$work/policy-client
(cd scripts/http3-edge && go mod verify &&
  go build -p 1 -mod=readonly -trimpath -o "$probe" ./cmd/policy-client)
"$py" -B scripts/verify_transport_legacy.py --edge "$edge" --curl "$curl" > "$work/legacy.json"
"$py" -B scripts/verify_transport_drain.py --edge "$edge" --curl "$curl" > "$work/drain.json"
"$py" -B scripts/verify_http3_private_policy.py --edge "$edge" --h3-client "$probe" \
  --curl "$curl" > "$work/policy.json"
"$py" -B scripts/verify_http3_provider_policy.py > "$work/provider.json"
"$py" -B scripts/run_linux_switch.py --root "$out" --proof "$work/package.json" \
  --sha256 "$sum" > "$work/linux-switch.json"
for mode in policy provider; do
  "$py" -B scripts/run_linux_provider.py "$mode" --go-archive "$archive" > "$work/linux-$mode.json"
done
```

The two private Mac policy scripts use a zero process exit and a structured
report. Their format has no top-level PASS field. Verify the contents as
in the offline tests. Leave a failure visible if the configured client,
image, compiler or digest differs. To disable, remove the lab profile and
use the conventional launcher. Follow the cached-client retirement steps
in [the lab guide](http3-go-lab.md).

## Version screening at e9502dd

The [inventory](../../benchmarks/results/2026-12-30-readiness/package-inventory-e9502dd.json)
binds each staged binary to the package report. All four linked exactly the
same six module versions and checksums. The compiler and standard library
were both 1.27.5. On 30 December the [official Go index](https://go.dev/doc/security/vuln/database)
reported its last change as 16 December 2026 at 21:59:06 UTC. Across these
eight version pins, all 328 applicable index rows had a fix version at or
below the pin. This count includes multiple branch fixes under one advisory
ID. qpack had no index entries. The [PyPI audit](../../benchmarks/results/2026-12-30-readiness/python-advisories-e9502dd.json)
with pip-audit 2.10.1 found no reported advisories among the exact 20
third-party Python dependencies. It skipped none. An initial parser rejected
repeated Go IDs. The verifier now retains every row and flags an ID if any
row lacks a fix or exceeds the pin.

This is an advisory snapshot. It cannot establish code reachability,
future coverage or approval. No new package signatures were issued.
System images, native libraries, test clients and deployment-specific
packages require their own release reviews. Refresh the inputs when pins
change and before a release decision. Keep the gate blocked for unresolved
high or critical findings pending explicit owner disposition.

The [Docker builder tag](https://hub.docker.com/v2/repositories/library/golang/tags/1.27.5-alpine)
reported index digest `sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa`.
The registry listed Linux ARM64
`sha256:03a6877afd64ab8dc5732dacba689a6a696f7463a1a71efee71fec74084025d1`
and amd64 `sha256:bb0124fdd77229d64a02467c0767f5b4f5909e3a16698c50044e5c9c972eddc5`.
The qualification builds above use the verified archives. No new builder
image was pulled or qualified by resolving this tag.

Use a checkout containing the verifier (`12ce0e158d22d767bfab6e7a655565df90e24d06`)
and the original package paths. The public metadata queries use no
application input. Verify that requirements.txt, uv.lock, go.mod and go.sum
still match the independently pinned package. The integrated package digest
was `c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc`.

```sh
"$curl" -q --fail --proto '=https' https://vuln.go.dev/index/db.json -o "$work/db.json"
"$curl" -q --fail --proto '=https' https://vuln.go.dev/index/modules.json -o "$work/modules.json"
"$py" -I -B -m pip_audit --disable-pip --no-deps --strict --timeout 10 \
  --cache-dir "$work/audit-cache" --vulnerability-service pypi -r requirements.txt \
  --format json --output "$work/runtime.json"
"$py" -B scripts/verify_transport_package_inventory.py --root "$out" \
  --proof "$work/package.json" --sha256 "$sum" --db "$work/db.json" \
  --modules "$work/modules.json" --audit "$work/runtime.json"
```

A nonzero audit exit needs investigation. Preserve all evidence, including
skipped packages and failed runs. For offline replay of the pinned snapshot,
use the recorded package test above. Online results may change over time.
