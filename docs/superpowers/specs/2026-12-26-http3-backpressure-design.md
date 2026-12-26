# Receiver-driven flow control for the managed HTTP/3 lab

The approved experiment for atrium-yzhv0r.15 addresses the [private-hop
counterexamples](../../transport/http3-live-buffers.md). It preserves the
[frozen P04 envelope](../../transport/acceptance-gates.md) and the existing
application, authentication, TLS and MCP paths. It applies only to an
explicitly selected cooperative producer in a networkless Linux test.
The conventional launcher and the existing Go lab remain rollback paths.

## Ownership

Each accepted exchange holds a fixed reservation until teardown. An
independent connection reserve covers ingress before handler admission.
The experiment admits 32 connections with 128 KiB of connection credit
and 64 KiB per stream inside it. Each of 64 exchanges reserves two 16 KiB
edge copies, two 32 KiB private payload windows and 96 KiB of headroom for
provider queues and egress. The worst case is 256 KiB per stream and
16 MiB aggregate. Reserved headroom alone cannot prove a provider bound.

A trusted managed producer and the edge share one outstanding-byte window
in each direction spanning both private links. Only a receiver can recycle
credit. The upload reader stops before reading past its allowance. The app
returns credit after its consumer processes the prior body slice. The app
reserves before producing response slices. The edge returns credit after
transferring bytes to the separately reserved synchronous copy path.
Partial progress does not reset an entire window. Limit each transfer to
16 KiB. A cancelled exchange closes the credit path and wakes blocked
peers. Admission does not wait in an unbounded queue.

## Interfaces and trust

The verifier selects the profile and creates a private temporary directory.
The supervisor gives the directory to the edge through its existing private
bootstrap. The edge assigns a fresh random name to each managed request and
replaces any caller-provided control header. The fixture validates the name
and uses a local Unix socket under the private directory for credit only.
The application receives the name after the normal ownership and identity
checks. No credentials, payloads, paths or control names are recorded in
observations. The edge removes internal response metadata. A missing peer,
invalid credit or timeout must not grant extra capacity.

The edge bounds Read(p) before accepting bytes and uses Close() to cancel
blocked credit I/O. The cooperative ASGI wrapper supplies receive() and
send(message) with the same ASGI event semantics and reports disconnect
on credit loss. The Linux lab bounds the transport callback size, TLS and
selector watermarks, socket queues and unsent write threshold. Observe
effective sizes and peaks separately. Do not rely on a kernel socket
setting or a write completion as an acknowledgement of application use.

## Evidence and rollback

Compare the unmodified and experimental paths at deterministic 0.5% loss
per direction. Exercise single H2 and H3 stalls, eight paused downloads,
concurrent blocked uploads and downloads, independent progress, integrity,
credit recovery after cancellation and overload refusal. Retain the full
five plus thirty minute run, raw counters and digests. Reject missing
evidence. Separate measured queue sizes, configured reservations, and
provable bounds. A legacy uncooperative sender, opaque provider queue or
unbounded public retransmission path cannot inherit this qualification.
Omit the experiment option to remove all cooperation requirements. No
Atrium change, public listener, deployment or security downgrade is part
of this work.
