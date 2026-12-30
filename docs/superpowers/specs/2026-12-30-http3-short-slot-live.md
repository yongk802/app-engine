# Testing short-request admission under the original deadline

The [simulated windows](../../../scripts/http3-buffer-lab/short-slot-wait.md)
do not establish a live improvement. This is a separate diagnostic on
Go 1.27.5. Preserve the published four-CPU results and the registered
five-CPU comparison on Go 1.27.2, including every unsent offer. Neither
the scorer nor this client changes a standard App Engine build.

## Inputs and order

Use the [isolated Linux procedure](../../../scripts/http3-buffer-lab/isolated/README.md)
and a clean measured checkout at
`9589f65c40949a3ed2d305f96f1dba2dc4c067bd`. Create private groups with
the same prepared kernel, initrd, modules and root image. Use five vCPUs,
6 GiB, no external interface, the fixed periodic reader, and the
unchanged private TCP policy in every arm. Check both compiler receipts
before starting the guests and the actual binary digests before and
after each run. The two builds share one identical edge.

| Client | SHA-256 of the build receipt |
| --- | --- |
| [Control](../../../benchmarks/results/2026-12-30-readiness/slot-control-9589f65.json) | `a38a8864c6acbca8ecc598806cfbe7a572697f73c795e2ca87cf487408364098` |
| [Wait](../../../benchmarks/results/2026-12-30-readiness/slot-wait-9589f65.json) | `8ec47ea362c776ad093fc37cea2864d42c04888aafc008edaa3b02a4f0449783` |

Use fresh guest names and one measurement at a time. Keep six short
workers per lane. The control records an immediate local miss when
no slot is free. The variant may wait only within the original 100 ms
from the scheduled offer. It must not start another client attempt at
or after the deadline. Neither arm retries.

| Order | Arm | Warm-up | Measured | Reader interval for process observations |
| ---: | --- | ---: | ---: | ---: |
| 1 | control | 2 s | 20 s | 0.5 s |
| 2 | wait | 2 s | 20 s | 0.5 s |
| 3 | control | 300 s | 1,200 s | 5 s |
| 4 | wait | 300 s | 1,200 s | 5 s |

The independent kernel survey interval stays 20,291,667 ns in all
four guests. Use the original lab prerequisites, including the private
certificate inputs, with `group` pointing to the chosen group's root.
Set `runner` to the clean measured checkout and `review` to a separate
checkout of `9e903b4709609693ab2e5fd7a51a66436da861dd`. Set `name` to a
new guest name, `arm` to `control` or `wait`, and `out` to a new private
output file. Use Bash with the prepared Python 3.12 environment.

```bash
extra=()
if [[ $length == smoke ]]; then extra+=(--smoke); fi
(cd "$runner" && "$python" -B scripts/http3-buffer-lab/isolated/run.py \
  "$group" "$name" private --upload-study fixed --isolate-client "${extra[@]}")
(cd "$review" && nice -n18 "$python" -B scripts/http3_slot_delivery.py \
  "$group/$name" --arm "$arm" "${extra[@]}") > "$out"
```

The collector can also consume a private copy after certificate-name
redaction with `scripts/http3_periodic_receipt.py` and lossless compression
of uncompressed JSONL files. Record the SHA-256 of that exact input and
keep the original run digest separately. The [offline checks](../../../benchmarks/results/2026-12-30-readiness/slot-delivery-tests-9e903b4.json)
exercise rejection of mismatched inputs. Stop to investigate any
unexpected build, workload, integrity, cleanup or accounting failure
before advancing. Keep all attempts, including failed ones.

## Interpretation

Compare short offers, accepted client attempts and completed responses
separately. Record local late wakeups, slot expiry, pre-send expiry,
admissions following a wait, successful responses after waiting and
all network or server failures. Retain due-to-completion as well as
worker time. Examine the peer lane, streaming, both upload p95 values
when supported by at least 200 successes, and host scheduling. Count a
verified completion after waiting as a delivered offer that encountered
a full lane. Different guests cannot establish the counterfactual fate of
the same request. Zero contention provides no evidence of a gain.

This comparison checks terminal queue accounting and survey metadata,
including compressed size. It does not replay every survey dump, establish
statistical superiority, replace a registered pair, or qualify P04. Keep
the issue open for unresolved delivery errors. Select the unmodified
resource client to roll back. The installed server remains default-off.
