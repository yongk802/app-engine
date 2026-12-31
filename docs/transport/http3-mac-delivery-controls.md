# What two-way Go parallelism buys on the Mac

**Keep Go off.** With four simultaneous clients, limiting the Go edge
to two logical processors improved large HTTP/3 throughput and CPU
per request. It also helped Caddy. Against equally tuned Caddy, Go
delivered the first response data earlier at p99. Neither stack
approached the incumbent nginx HTTP/2 throughput or CPU efficiency
on this loopback path.

## Four clients

All **819,200** timed responses and **2,400** additional primes
succeeded. The numbers below are medians of paired changes from the
same 20 blocks. File precedes JSON in each pair. Each is 1 MiB.

| Native H3 with two processors vs | Rate change | CPU per success | First data p99 | Completion p99 |
|---|---:|---:|---:|---:|
| Native H3 automatic | +13.6%, +12.6% | −41.1%, −39.8% | −3.2%, +16.5% | −9.6%, +0.9% |
| Caddy H3 automatic | +13.6%, +12.8% | −39.7%, −40.5% | −39.9%, −13.9% | −10.8%, −5.4% |
| Caddy H3 two | +1.4%, −1.9% | −1.5%, +0.7% | −37.6%, −17.3% | −2.7%, −0.4% |
| nginx H2 | −47.9%, −46.7% | +176.3%, +173.7% | −4.0%, −19.9% | +32.7%, +32.5% |

The full joint gain test passed for both large H3 cases against
automatic Caddy. Against automatic Go, the improvement in throughput
and cost was clear for both. The intervals for first data p99 still
allowed a regression over 10%. On Caddy alone, the same scheduler
change raised throughput by 10.8% and 12.3% and reduced CPU by 39.3%
and 40.0%. Using only its automatic setting would overstate the
benefit of native integration.

Against **equally tuned Caddy**, both large H3 cases met the
non-regression margins. The file CPU ratio had an upper bound of
1.00015, so rounding it to 1.000 cannot establish a gain. JSON
throughput and CPU were inconclusive. The intervals for first
response data p99 favored Go, by 16.4–59.3% for files and 3.0–32.8%
for JSON. Median block p99 values were 7.77 and 8.74 ms for Go,
versus 12.03 and 11.27 ms for Caddy. The intervals for completion p99
included parity in both cases.

Against **nginx**, Go H3 spent 7.70 and 7.82 ms of CPU in the
edge alone, versus about 4.00 ms for nginx and its engine combined.
Go H2 served the two large transfers 15.9% and 19.3% faster than
nginx H2. It cost 22.1% and 22.5% more CPU per result, even after
tuning. Native H1 gained 14.5% and 18.7% in throughput over nginx H1,
but the CPU intervals crossed the 10% margin.

Fresh H3 metadata still reached just 49.8% of tuned Caddy's rate and
40.9% of nginx H2's, at 2.25× and 3.94× their CPU. With front and
private connections warm, the candidate used 0.405 ms of CPU per
success. That was still 76% more than nginx H2. Warming is a major
part of this result. The experiment does not authorize reuse across
front connections or identities.

## Sixteen clients

All **430,080** timed responses and **6,720** primes succeeded.
The large-transfer gain against tuned Caddy remains unproven.
The measurements cover warm connections only.

| Native H3 with two processors vs | Rate change | CPU per success | First data p99 | Completion p99 |
|---|---:|---:|---:|---:|
| Native H3 automatic | +20.2%, +19.5% | −41.5%, −42.0% | −2.4%, +2.5% | −17.6%, −12.0% |
| Caddy H3 automatic | +22.7%, +20.3% | −42.2%, −42.4% | +9.5%, +10.3% | −17.6%, −16.6% |
| Caddy H3 two | −0.7%, +0.1% | −1.9%, −2.8% | −4.4%, −9.0% | −2.0%, +4.7% |
| nginx H2 | −51.2%, −51.7% | +195.5%, +194.7% | −23.9%, −29.3% | +93.3%, +101.5% |

The first-data p99 intervals crossed the cost margin against
all three H3 comparisons. Caddy itself gained about 21% in
throughput at 41% less CPU with two processors. Against tuned
Caddy, native H3 used less CPU for JSON with an upper ratio
bound of 0.9914, but the file upper bound was 1.00038. For
files, first-data p95 improved by 23.4% with an interval of
18.2–28.8%. The four-client first-data p99 advantage was no
longer conclusive. Small warm metadata p99 took 47.8% less
time than tuned Caddy, with a ratio interval of 0.497–0.602.
Metadata rate and CPU intervals included parity.

The largest gap is throughput per unit of CPU. For example, on
files, native H3 delivered 220 responses/s at 10.92 ms CPU per
response. nginx H2 delivered 457 responses/s at 3.68 ms CPU.
Native H3 got the first data to the client sooner, yet needed
roughly twice as long for the last byte at p99. With native H2
the large response rates overlapped nginx H2, while CPU rose by
31–34% and completion p99 rose by about 25–26%.

## Resource and host checks

No positive work was missing, silently retried by the test driver,
misdelivered or left running. All server teardown receipts were
clean. The extra 3,904 preflight requests and 912 preflight primes
are separate from the 1,249,280 timed responses and 9,120 primes.

| Clients | Native arm | Dedicated completions | Ordinary overflow | Large late FIN | Metadata late FIN | Private hits | Lease dials |
|---:|---|---:|---:|---:|---:|---:|---:|
| 4 | auto | 123356 | 0 | 4 | 1 | 143350 | 21045 |
| 4 | two | 123359 | 0 | 1 | 2 | 143358 | 21039 |
| 16 | auto | 68579 | 14621 | 0 | 0 | 102400 | 1600 |
| 16 | two | 68438 | 14761 | 1 | 0 | 102398 | 1601 |

These totals include primes. Delayed evidence of an empty H3
request body kept those requests on the ordinary fresh path and
in the results. At 16 clients, 29,382 of 166,399 eligible large
transfers used the ordinary file reader when all eight dedicated
workers were busy. These fixtures were immutable. The ordinary
reader in this build does not perform the dedicated reader's file
identity checks under saturation. This needs separate treatment
before considering any use beyond these fixtures.

The Mac was shared. A separate low-priority observer recorded
aggregate load averages every 15 seconds, in hundredths, along
with wall time in ns and scheduling lag in ns. Its 105 samples for
the primary series start during block three. The 87 stress samples
cover all 20 blocks. One-minute load ranged from 16.37 to 36.09
and from 16.45 to 29.36 respectively, with a median of 19.96 in
each. The observer used 9.30 and 7.44 ms of CPU in total. Early
four-client blocks took as long as 133 seconds compared with
81–89 seconds for blocks 7–20. No block was removed, adjusted or
repeated. Aggregate load cannot identify which process caused a
slow block. Recheck on the target host before choosing a setting.

Treat the two-processor cap as a lab hypothesis. It affects the
entire edge, with results dependent on concurrency, workload and
OS. Keep the [cancellation and drain checks](http3-delivery-scheduling.md)
separate. These trials do not measure remote desktop, mobile
devices, uploads, authenticated MCP or impaired links.

## What was compared

The [registered comparison](../superpowers/specs/2026-12-31-http3-mac-delivery-controls.md)
uses clean source `baf045383ab2cd96d788372dd75bb433c947c3d9` and
reference engine `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`. It
follows the [scheduler screen](http3-delivery-scheduling.md). The host
is a 16-core M4 Max with 64 GiB, macOS 26.5.1 and the pinned Python
3.15.2 environment. Each block uses a new synthetic certificate
authority and leaf. No live apps, user data or credentials enter
the trial. All listeners are temporary on IPv4 loopback. No loss was
added. The native edge does not advertise H3.

The candidate includes the opt-in delivery changes, eight dedicated
file workers, Go 1.27.5, quic-go 0.67.0 and mutually authenticated
hybrid TLS on the private hop. Its whole edge process uses either
automatic scheduling (16) or two-way Go parallelism. Caddy uses the
same settings for H3. nginx 1.31.7 serves H1 and H2. Both controls
use the earlier plaintext loopback hop to the release Uvicorn server.
They do not implement the candidate's protected private envelope.
This is a stack comparison. The individual costs of TLS, toolchain,
routing and proxy implementation cannot be isolated across stacks.

The official [Caddy 2.11.9 release](https://github.com/caddyserver/caddy/releases/tag/v2.11.9)
for Mac ARM64 uses Go 1.27.3 and quic-go 0.63.0 per its build
metadata. Its SHA-256 archive and executable digests were
`d075afc620376679a77b453399bf7ada264cab3280b2833e4ed1372abc0c1c13` and
`151fe2febcc0e7baf8a88d2e206953b813975aca3b0e35dd5573d826972caecd`.
The archive also matched the release SHA-512 manifest. These
checks do not verify a release signature. The Mac runner pins the
executable before use. It reuses the [isolated configuration](../../scripts/http3_mixed_server.py)
and verifies Caddy's [scheduler startup message](https://github.com/uber-go/automaxprocs/blob/v1.6.0/maxprocs/maxprocs.go#L98-L113).
No administrative endpoint, certificate automation, early data or
session resumption was enabled. Each Go edge independently reported
its actual starting and ending parallelism.

The pinned conventional client and H3 driver each use four-way Go
parallelism. Every response must use its assigned wire protocol,
verified TLS 1.3, X25519MLKEM768, AES-128-GCM and the expected
connection lifecycle. Each worker owns one connection for a warm
case. Fresh metadata uses a new connection for each request. The
client measures first **body data**, compares each byte with the
expected content and requires exact EOF. CPU is process time in
the edge and engine divided by completed requests. It excludes
the client. Throughput is successful requests per elapsed second.
Client primes are verified and excluded from the measured bracket.

Both 32-request preflights passed in both directions. The largest
max/min rate ratios between preflight repetitions on one case
were 2.69 at four clients and 1.39 at sixteen. Short preflights
are useful checks on correctness and weak performance evidence.
We pinned the summaries before timing and counted no probe as
a timing replicate. The full series used 1,024 responses per
case in each of 20 paired blocks. Every setting appeared four
times in each position. The [detailed tables](http3-mac-delivery-tables.md)
cover every assigned comparison, including conventional paths, with
95% pointwise bootstrap intervals and process medians. Intervals
are for the paired median across blocks. They do not cover all
comparisons simultaneously.

## Saved evidence

The [four-client preflight](../../benchmarks/results/http3-static-delivery/mac-reference-4-probe/)
and [timed blocks](../../benchmarks/results/http3-static-delivery/mac-reference-4/)
and the [16-client preflight](../../benchmarks/results/http3-static-delivery/mac-reference-16-probe/)
and [timed blocks](../../benchmarks/results/http3-static-delivery/mac-reference-16/)
include the complete plans, per-request timings, server resource
receipts, paired ratios and replays. The timing runs additionally
include aggregate host load. The [offline checks](../../tests/test_http3_mac_delivery_controls_evidence.py)
pin every compressed file, verify the preflight dependency and
reconstruct the results. No secret material, request body or
certificate private key is included.

## Reproduction

Use the pinned [Mac environment and client](http3-reference-cells.md),
the clean measurement revision above and an absolute private scratch
directory outside the checkout. Supply the verified Mac executable
as `caddy`. Run the two preflights before timing either series.
Derive pins only after replaying and reviewing each probe.

```sh
set -eu
run_mac_delivery_controls() {
    "$py" -B scripts/run_http3_mac_delivery_controls.py --client "$client" --caddy "$caddy" "$@"
}
for n in 4 16
do
    run_mac_delivery_controls --workers "$n" --output "$LAB/mac-$n-probe"
done
for n in 4 16
do
    pre="$LAB/mac-$n-probe"
    digest=$("$py" -B - "$pre" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, "scripts")
import http3_mac_delivery_controls as c
root = Path(sys.argv[1])
data = c.replay(root)
assert data == c.ref.load(root / "summary.json.gz")
print(c.ref.digest(data))
PY
)
    run_mac_delivery_controls --workers "$n" --preflight "$pre" --preflight-sha256 "$digest" --output "$LAB/mac-$n"
done
```

For offline verification on the results branch, check the archived
digests and recompute the intervals and ratios.

```sh
"$py" -B -m pytest -q tests/test_http3_mac_delivery_controls*.py
```

The earlier [readiness verdict](native-readiness.md) still governs.
No change to the frozen thresholds, default service or deployment.
Remove the experimental tags and omit the static lab and file worker
settings to return to the ordinary lab binary. Keep Go disabled.

## File delivery at capacity

The [checked overflow experiment](http3-checked-overflow.md)
measured the cost of preserving file identity checks after all
eight dedicated workers fill. It keeps this earlier series intact.

The [larger confirmation](http3-overflow-scheduling.md#confirmation-on-20-new-blocks)
then found a joint H2 file gain against the original reader, with
some H3 tail intervals still inconclusive.

On [a separate Linux path with 50 ms round-trip delay and loss](http3-delivery-path.md),
the candidate delivered files 52.2% faster than nginx H2 at 3.39
times the CPU per file. It gained 4.1% in throughput and saved
11.8% CPU on files against the earlier Go control.
