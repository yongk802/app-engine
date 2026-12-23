# Standalone transport network lab

The lab applies reproducible link profiles to trusted synthetic workloads between two private Linux network namespaces. It uses the same path for TCP and UDP. It can run on a disposable Linux Docker host or a Linux Docker VM on macOS. All application fixtures run inside the image. Use the same lab image, effective profile, seed, workload parameters and topology for every comparison arm.

## Run the link checks

```sh
docker build --tag app-engine-transport-network-lab:local scripts/network-lab
python3 scripts/transport_network_lab.py \
  --image app-engine-transport-network-lab:local \
  --profile primary --seed 20261222 --probe-packets 1200 > primary.json
```

Use Linux with veth, `sch_netem`, `sch_ingress`, `cls_flower` and `act_gact` available. The Linux kernel and `tc` must support reporting a configured `netem` seed. The supplied image includes `iproute2`, `ethtool` and Python. The kernel comes from the Docker host or VM. The lab checks its topology before creating any interfaces and emits failed or blocked receipts for conditions it cannot verify.

Docker runs the lab with no network attachment or published ports. The worker checks for a loopback-only outer namespace and a lack of default routes. It creates task-owned interfaces and drops privileges before executing either workload role. Use a disposable Docker host and a trusted workload image. The worker needs capabilities for namespace creation, traffic shaping, privilege changes and process cleanup. Short-lived processes hold the namespaces, so Docker's default security profile can stay active and the lab needs no namespace mounts. The worker checks that the processes exit and that cleanup leaves only loopback. There is no App Engine service to restart or configure.

| Profile | Applied behavior | Link observation |
| --- | --- | --- |
| `clean` | Private veth at its uncapped rate | TCP and UDP echo and a 128 KiB TCP bulk echo |
| `primary` | 25 ms delay and independently seeded 1% random packet loss per direction | 50 ms added median UDP RTT, missing round trips and per-direction qdisc counters |
| `burst` | 50 ms RTT and seeded Gilbert–Elliott loss | RTT, ordered missing samples and qdisc counters |
| `jitter-bandwidth` | 50 ms RTT, 5 ms one-way jitter and 8 Mbit/s per direction | RTT variation and reduced TCP bulk echo rate |
| `disconnect` | Private client interface down and back up | TCP unavailable during the outage and reachable after restoration |
| `udp-blocked` | Drop outbound IPv4 and IPv6 UDP on the client link | IPv4 UDP echo stops, IPv4 TCP echo still works and filter counters show drops |
| `nat-rebind` | Synthetic relay switches its upstream source port | Server observes a changed port from one logical client socket |
| `path-migration` | Synthetic relay switches to a different client address and veth with a source-based route | Server observes the new address, with both routes captured in the receipt |

Override `--rtt-ms` for 1, 10, 50, 100 or 200 ms RTT, and `--loss-percent` for 0, 0.1, 1, 3 or 5% per-direction random loss. `--jitter-ms` applies per direction and `--rate-mbit` caps each direction separately. A seed identifies a reproducible loss configuration. Actual packet decisions also depend on send order, offloads, packetization and retransmissions. Record both qdisc outputs and observations. UDP samples measure round trips, and their missing fraction combines both directions and any probe timeouts. A rare-loss trial with no missing probes fails the harness smoke criterion. Freeze the sample count, seed and uncertainty policy before running matched qualification arms.

## Run an image-contained workload

Pass `--workload workload.json` with a manifest such as the following. Both argv arrays run inside the lab as UID and GID 65534. Build any needed binaries, test certificates and synthetic fixture data into the lab image. Use the supplied image as the base for custom fixtures.

```json
{
  "schema_version": 1,
  "startup_delay_ms": 500,
  "server": ["python3", "/lab/transport_network_probe.py", "server"],
  "client": ["python3", "/lab/transport_network_probe.py", "observe", "100"]
}
```

The server binds `AE_LAB_SERVER_IP` and the client connects to that address through `AE_LAB_CLIENT_IP`. An alternate address is available as `AE_LAB_ALTERNATE_CLIENT_IP` for the path profile. Use the `AE_LAB_EVENT` value to select fixture behavior. The client exits with its assertion status and emits a single synthetic JSON object of at most 8 MiB. Keep client receipts free of credentials and application data. The lab records the manifest digest, client outcome, cleanup and qdisc counters before and after the workload. With `disconnect`, the lab requires the client process to span the timed outage and restoration. The workload must independently assert its own recovery and application outcome. Tuple changes in the two path profiles exercise synthetic UDP probes. A real workload must drive and verify its own rebinding or migration.

Use equivalent client arguments and synthetic operations for direct incumbent TCP, conventional proxy H3 and native H3. Start with 1, 10, 50, 100 and 500 clients and 1, 4, 16, 32 and 64 streams, using the [frozen gate limits](acceptance-gates.md) to select a safe test envelope and independently recording unsupported cells. Use `--timeout` to allow a fixture’s declared short or sustained duration. Verify actual negotiated protocol and routed hops in the client receipt. The current link checks supply lab smoke evidence. Proxy comparisons and native candidate evidence belong to the [qualification plan](qualification-plan.md).

The hosted CI runs the live lab tests on the Linux Python 3.12 lane. Developers can run them with `APP_ENGINE_NETWORK_LAB_IMAGE=app-engine-transport-network-lab:local uv run --locked python -m pytest tests/test_transport_network_lab.py`.

The [saved link receipt](../../benchmarks/results/2026-12-22-transport-network-lab.json.gz) contains the exact arguments, image and kernel identities, raw samples, route and qdisc observations, and cleanup for all eight presets and four additional sweep points. Use `gzip -dc` to read it as JSON.
