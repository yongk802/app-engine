# Cost of the upload diagnostic observers

This is a separate exploratory study for atrium-yzhv0r.27. It has no
authority to replace any offer, repair the registered paired comparison
or pass P04. Use only standalone App Engine
`929009dd934dc02292fd53919238b19abf6e66f0` and its own lab-overlay edge and
client binaries. Keep the reader, placement, request limits and fault
schedule unchanged. One networkless five-CPU Linux guest runs at a time.

## Question

Does reusing a response timing class or avoiding construction of an
unchanged empty TLS sample reduce measured observation work without
changing the accounting or losing delivery? Keep the real provider
reads, queue transitions, full first and last samples, stream close
behavior and bounded waits.

The offline [microprofile](../../../benchmarks/results/2026-12-30-readiness/observer-cpu-929009d.json)
and [focused suite](../../../benchmarks/results/2026-12-30-readiness/observer-tests-929009d.json)
are the motivation. Check every timing and allocation state digest within
each case. Do not use the size of an idle-sampler improvement to estimate
engine capacity.

## Guest sequence

Use a separate private group and output archive. Start after a serialized
measurement guest has exited. Require the previously verified procedure
in the [lab README](../../../scripts/http3-buffer-lab/isolated/README.md).
Keep `private --upload-study fixed --isolate-client` in every arm.
Set `--instrument-cost` explicitly on all controls and variants.
No results belong in the registered upload tree.

1. Run two short blocks with `--smoke` (2 seconds warm-up and 20 measured).
   Order the first as control, stream, tls, both. Reverse that order
   in the second. Each arm uses a fresh guest.
2. After the short arms demonstrate verified workload and accounting,
   run one longer diagnostic block in the order control then both,
   300 seconds warm-up and 1,200 seconds measured. Compare the same
   windows. Report any failures or resource increases. One block cannot
   establish statistical superiority or satisfy the 30-minute P04 test.

Require the clean revision, image, CPU masks, effective variant, binary
digests, verified protocol, timing, stream and upload integrity, and
bounded queue and release checks. Stop and investigate on an unexpected
security, accounting, cleanup or configuration failure. Keep short misses
as outcomes. Record scheduled versus delivered work, engine and whole-stack
CPU, late engine callbacks, bytes and measurement windows. Only show
upload p95 with at least 200 successful observations in a lane. Record
host context, never exclude a slow arm and never replay a lost request.

Roll back by removing the diagnostic switch. No installed supervisor or
production profile consumes it.

## Independent check

Use the [delivery reader](../../../scripts/http3_observer_delivery.py)
at `a8c48c583757bd822c632ce6726f10e345b4a654` and the original clean
guest builder above. Supply the independent preflight digests of both
executables, the explicit variant and the exact guest files. For a
redacted archive use the versioned certificate-name export and verify
its original run hash before analysis.

```sh
nice -n18 .venv/bin/python -B scripts/http3_observer_delivery.py "$guest" \
  --variant "$variant" --edge-sha256 "$edge_sha" --client-sha256 "$client_sha"
```

The [reader tests](../../../benchmarks/results/2026-12-30-readiness/observer-delivery-tests-a8c48c5.json)
use synthetic data. `SHORT_MISSES` preserves local losses. A zero exit
can therefore coexist with incomplete delivery. Keep the older four-CPU
and duration exclusions in each receipt.
