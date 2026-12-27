# Private TCP delivery and cancellation under isolated CPU load

**The Go lab remains off by default. P04 remains open.** Both enabled
runs delivered every measured request and passed the resident-memory
checks. Both missed a required observation of simultaneous buffer use.
This is evidence from one cooperative application in an offline lab.

## Changes and rollback

The opt-in Go lab sets `TCP_NODELAY` on the two private engine listeners
and on each accepted connection before TLS. The Go bridge applies it
before the readiness handshake and before TLS in both request pools.
The cooperative fixture applies it on its listener and accepted sockets.
The observed HTTPX transport supplies the option at connect time.
The health client, Go dialer and HTTPX client already had it enabled
in the control. We checked the result of each connection with
`getsockopt`. No front-end TCP socket, UDP socket or Unix credit channel
is targeted by this policy.

The dedicated MCP gateway has a different evidence boundary. We explicitly
enable the two nginx location directives for the TLS upstream. In
[nginx 1.26.3](https://github.com/nginx/nginx/blob/release-1.26.3/src/http/ngx_http_upstream.c#L1605-L1630)
that branch calls the [TCP option setter](https://github.com/nginx/nginx/blob/release-1.26.3/src/core/ngx_connection.c#L1393-L1436)
before the handshake and fails the request on error. Successful strict
mTLS gateway calls and direct engine-side readbacks support that path.
We did not read the option on the nginx worker's own descriptor.

Use the measured `private-control` profile to restore the old private
listener policy. It keeps client defaults, strict TLS, the dedicated
MCP gateway and the same socket ceilings. To bypass the lab entirely,
leave the standalone launcher on its existing conventional profile.
Neither trial requires a public bind, service update or Atrium restart.

## Measurement contract

The [frozen plan](../superpowers/specs/2026-12-27-http3-private-tcp-design.md)
retains the [dispatch workload](http3-dispatch.md), including the
16-request identity limit and six short request slots per lane. The owner
used HTTP/3 and the player HTTP/2. Each lane offered ten short requests
per second, maintained eight replacement event streams and sent one
1 MiB upload every five seconds. TLS used the public chain and the strict
X25519MLKEM768 policy. The test shim dropped every 200th QUIC datagram
in each direction. This controls injected loss only.

Each run started a new loopback-only Linux VM with 6 GiB of memory
and four virtual CPUs. CPU 0 ran clients, nginx and sampling, CPU 1
the Go edge, CPU 2 the fixture and CPU 3 the engine. The host's
physical cores were shared. Every second we sampled the allowed CPU
mask of the visible threads for each role. Scheduling counters identify
runnable wait in the guest. They cannot reconstruct the host scheduler.

Use the [replay and collection guide](../../scripts/http3-buffer-lab/isolated/README.md)
to rebuild the evidence. The initial guest checks are preserved,
including the early nonempty output directory, omitted knowledge pack,
missing Linux diagnostic modules and missing app shutdown receipt.
None contributes to performance or release acceptance.
