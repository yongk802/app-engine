# Go patch update for the standalone lab

Use Go 1.27.5 (2026-12-08) as the minimum compiler in the three
standalone QUIC modules. Pin this exact version in the lab build checks
and digest-pinned builder images. Keep the quic-go graph and sums.
The [Go release history](https://go.dev/doc/devel/release) records
security fixes in certificate and HTTP handling after our 1.27.2 build.
The [release archive](https://go.dev/dl/) supplies per-platform digests.
Use a private side-by-side compiler. Never upgrade another application's
toolchain, modify the executing service, or replace a measured binary.

Keep the original comparison and its qualification scripts at their
registered commits. New builds must reject the older compiler, stale
VCS identity and changed hashes, including the provider and queue
instrumentation builds. The existing Linux profile uses the official
Linux ARM64 Go distribution supplied by digest instead of its older
image, in an ephemeral filesystem inside the same networkless container.
Confirm unchanged conventional operation, both TLS hops, UDP, fallback,
active drain and rollback with fresh pinned binaries. Retain failed
and successful attempts. Package signatures, advisory coverage, CPU,
latency and memory claims need their own matching evidence.

Leave the transport off. To back out, omit the experimental Go profile
and use the supported conventional path. Historical compiler artifacts
remain restricted to reproducibility on private test fixtures.
