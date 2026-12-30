# Matched transport diagnostic with 0.5% random loss

Compare the [frozen managed workload](../../transport/acceptance-gates.v1.json)
using the [corrected HTTP/3 client](../../transport/http3-mixed-upload-retry.md)
on the same reference Mac. Hold the runner, software, private container
resources, client pools, capture window, payloads and loss settings fixed.
The requested loss rate is below the frozen P02 treatment of 1% in each
direction. This comparison gives **no P02 or P03 release credit**. Omit
P99 and P99.9 for the 512 requests per arm. Never discard a loss, late
completion, refusal or failed run.

## Isolation

Use only the pinned local ARM64 image identified by
[the runner](../../../scripts/http3_mixed_containers.py). One read-only
container runs the unprivileged [server](2026-12-30-http3-mixed-server.md)
and [client](2026-12-30-http3-mixed-epoch.md) under UID 65534, no
capabilities, 4 CPU quota and 1536 MiB RAM. Only private loopback is
available. A separate container with only NET_ADMIN joins this exact
container's isolated network namespace by full ID after verifying the
test label, network isolation, read-only root, lack of published ports and
process state. The [shaper](../../../scripts/http3_mixed_shape.py) checks
the namespace inode against the workload guest before any changes.

Use 1500 MTU, disable TSO, GSO, GRO and UDP segmentation, and install
two separate netem queues matching only the selected public-facing port
inside the private guest. Apply 25 ms per direction with no jitter, no
extra rate cap, 0.5% independent random loss and adjacent direction seeds.
The third band carries unshaped traffic including private-hop messages.
The MTU and offload choices affect the whole disposable loopback link,
including the private hop. This controlled comparison does not reproduce a particular handset, network or baseline veth device.
Record the actual rates in both directions over the probe, sessions,
workload and cleanup. Require less than 1% observed in each direction in
the full diagnostic. The tiny connectivity probe is for configuration and
reachability only. Check kernel data, device restoration and teardown
independently. Remove only the exact containers created for this attempt.
Forced container removal precludes a pass.

## Order

Use the incumbent `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`
behind single-process nginx H2 and Caddy H3. Use the supervised candidate
`e9502dd0d6167bb3336f3373a328b7415c17e69c` and its packaged Go 1.27.5 H3 edge with the
compatibility policy and authenticated private TLS. The pinned Alpine
client does not prove strict hybrid support. Record both application
source archives, image, harness and edge hashes. Generate one ephemeral
test identity per block and send only to its private workload guests.
Never export credentials or raw process logs.

| Step | Client to edge / edge to client seeds | Ordered arms |
| --- | --- | --- |
| Connectivity | 20261222 / 20261223 | nginx, Caddy, Go |
| Control repeatability | 20261222 / 20261223 | nginx, Caddy, Caddy, nginx |
| Control repeatability | 20261224 / 20261225 | Caddy, nginx, nginx, Caddy |
| Paired diagnostic | 20261222 / 20261223 | nginx, Caddy, Go |
| Paired diagnostic | 20261224 / 20261225 | Go, Caddy, nginx |

Run from a clean isolated checkout with the same Go toolchain, Python
and staged proof as the [package rehearsal](../../transport/http3-packaged-lab.md).
Use a private, empty parent directory for the new output folders. Select
one step per invocation. Verify the previous summary digest and inspect
the control ratios before proceeding. Do not overlap timed reference
series. The probe sends no sustained workload.

```sh
umask 077
run_mixed_diagnostic() {
    "$py" -B scripts/run_http3_mixed_diagnostic.py "$1" --root "$pkg" \
        --proof "$proof" --sha256 "$pin" --out "$scratch/$1" "${@:2}"
}
run_mixed_diagnostic probe
run_mixed_diagnostic control --previous "$scratch/probe" --previous-sha256 "$probe_hash"
run_mixed_diagnostic mixed --previous "$scratch/control" --previous-sha256 "$control_hash"
```

Stop on an unverified stage. Retain every attempted arm, including
incomplete blocks. Compare p95 measured from scheduled enqueue, per-role
CPU and stack CPU for each complete eight-epoch batch against both controls.
Report both paired ratios separately. Two seeds give descriptive evidence
only. Revert by ending the lab. The App Engine launcher remains unchanged.
