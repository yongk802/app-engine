# What Atrium could reuse

This assessment for `atrium-yzhv0r.29` concerns a possible future project.
**Keep Atrium on its current path.** App Engine has demonstrated a way to
add transport metadata to an existing FastAPI app. Its network trials do
not establish faster remote desktop, faster model responses or a better
mobile experience in Atrium. This work made no changes to Atrium.

The [paired mixed trials](http3-mixed-reference.md) illustrate why
that distinction matters. Both H3 paths beat nginx H2 for short requests
while streaming and uploading. Caddy beat the supervised Go edge on both
p95 and CPU in both triplets. A separately maintained HTTP/3 proxy remains
a relevant control for an Atrium trial. None of these timings measures
input latency, frames, battery or remote desktop behavior.

In the [conventional comparison](http3-reference-series.md) the Go
stack exceeded the CPU margin in all 70 secured comparisons that had a
complete interval. At the median across those cells it served 0.729
times the incumbent throughput and used 1.743 times the CPU per response.
This matters even for clients that never choose HTTP/3. A future trial
must protect the ordinary HTTPS path and its fallback budget. The two
other comparisons share an nginx warm-up failure and cannot estimate
relative speed.

A [separate connection reuse experiment](http3-private-read-study.md)
lowered CPU in the Go and Python stack. Its paired latency bound still
exceeded the predeclared limit. A private connection policy can change
performance even with the same public protocol. Keep the incumbent
connection settings as an explicit control in any later comparison.

## Which pieces can travel

* The [versioned ASGI boundary](asgi-boundary.md) is the first candidate.
  The [standalone consumer](independent-consumer.md) exercises an unrelated
  FastAPI callable under Uvicorn over private Unix IPC with its own
  authorization. It uses no App Engine registry, owner account or app logic.
  This proves local HTTP/1.1 integration. It does not test an Atrium route
  or establish independent packaging of the full network runtime.
* The [Go lab design](http3-architecture-decision.md) supplies examples
  of supervised lifecycle, strict TLS profiles, TCP fallback, bounded
  admission and drain. The [packaged trials](http3-packaged-lab.md)
  show where these were measured. The App Engine launcher, private-hop
  identity mapping, MCP gateway, principal keys and policy still need a
  host-specific implementation and review. Do not install that edge as a
  general-purpose Atrium listener.
* The [event vocabulary](observability.md), [recovery cases](execution-recovery.md)
  and [qualification matrix](qualification-matrix.v1.json) can inform
  measurements. Recreate fixtures, thresholds and effect counters for
  Atrium. Keep identities, user content and secrets out of test artifacts.
  An ASGI send return is evidence at that boundary. A client receipt and
  a durable application commit need their own observations.

## Select work by user-visible behavior

The paths below are proposals. Each needs a same-build comparison with
the existing Atrium path using an isolated, non-production fixture. Keep
long-running operations and their access decisions in the existing runtime.

| Workload | First experiment | Stop condition |
| --- | --- | --- |
| Model tokens and app events | Replay a fixed producer schedule and compare first visible token, event gaps and render lag while a file transfers. | Missing, reordered or duplicated events, slower tails, or growth in queued bytes. |
| Distributed agents | Authenticate each peer anew on reconnect. Resume a read-only event feed from a scoped cursor. | An old credential works after revocation or an unrelated peer can resume the feed. |
| Supervisor and workers | Separate control deadlines from output flow control. Record dispatch, accepted work and terminal ownership under a slow consumer. | A transport retry creates another worker or substitutes a connection ID for execution ownership. |
| Remote execution control | Start with read-only status. Check acknowledgements, user grants, expiry and audit linkage before considering commands. | A late or replayed request can trigger an effect, or a failed link leaves the outcome ambiguous to the user. |
| Workspace operations | Compare listing and read latency on a synthetic tree under the caller's existing path policy. | Changed path, link, permission, tenant, or cache behavior. |
| File transfers | Check streaming checksums, range support, aborted transfers, temporary file cleanup and progress alongside small requests. | A partial write becomes visible or memory or control latency exceeds its budget. |
| MCP | Reuse standard clients. Check each protocol version, role, bearer and independent discovery and execution permissions. Preserve the machine-certificate boundary. | Any permission broadening, protocol drift, side-effect duplication or dependency on a custom client. |
| Telemetry | Measure delivery lag, dropped event counts and process CPU with a bounded low-priority queue. | Telemetry delays cancellation, loses required audit records or contains private application data. |
| Session recovery | Replay a retained sequence from an authorized high-water mark. Explicitly report expired history and unknown outcomes. | Another user or an obsolete session can resume, or the client silently repeats a write. |
| Cancellation | Measure client intent to upstream stop, child health after the stop and time to release resources. Track committed effects separately. | An unrelated task stops, cancellation is only local, or an already committed effect is reported as undone. |

### Remote desktop and mobile

Measure the actual channel carrying input, display updates and audio before
choosing an experiment. An HTTP upgrade affects only traffic that traverses
that path. An independent media or remote-input protocol needs its own
transport decision. Preserve existing WebSocket upgrade behavior. Keep
the separately owned media extension outside the application server work.

For remote desktop use controlled, timestamped input and display fixtures.
Compare input-to-visible-update p50 and p95, freezes, frame delivery,
dropped input and reconnect time while a second session copies a file.
Separate encoder, network, decoder and rendering costs. For mobile compare
cold and reused sessions, time to usable content, stream gaps, resumed event
order, bytes and battery on representative hardware. Include a real browser
and a supported native client, switching networks and blocked UDP. Record
the negotiated protocol on **each** path. A fallback to TCP can hide the
cost of an unsuccessful QUIC attempt. No such product trial was run here.

## A reversible sequence for a separate, approved project

1. Pin an Atrium build, client set and conventional baseline. Trace the
   actual ingress, peer identity, cookie and origin checks, streaming
   response behavior, worker authority, media ownership and failure modes.
   Freeze acceptable deltas for latency, throughput, CPU, memory and
   battery before benchmarking. Require equivalent authorization, complete
   delivery and no duplicate effects across every supported profile.
2. Keep FastAPI routing, middleware, lifespan and state ownership. In a
   private test environment compare the original callable with a single
   optional ASGI adapter under the existing server. Reject missing required
   identity context. Verify the original path still works independently.
3. Only after that comparison passes, trial an additional supervised
   listener on an isolated, unadvertised origin with explicitly opted-in
   clients. Route both paths to **one** existing state owner through a
   protected entry point. Never start a second supervisor or allow the
   public client to supply trusted peer metadata. Bind identity and grants
   to authenticated context across both paths. Keep TLS early data off.
4. Start with one read-only endpoint, then an event stream and an integrity
   checked download. Compare Uvicorn, a maintained HTTP/3 proxy and the
   proposed native path with matched hardware, traffic and impairment.
   Include idle, overload, certificate rotation, interrupted streams,
   listener failure, recovery and UDP fallback. Count every scheduled offer.
   Seek an independent security review of identity, replay, process
   boundaries, request translation, resource limits and observability.
5. Any later canary needs separate owner approval, clear rollback triggers
   and a tested fallback. Alt-Svc affects an origin. Keep it disabled for
   unrelated clients and paths. Before enabling it, prove withdrawal with
   primed clients. Keep unsafe writes and media on their existing paths
   until separately justified.

On rollback, stop assigning new work, withdraw any advertisement, retain a
verified TCP path and drain admitted work to a deadline. Reconcile committed,
cancelled and uncertain operations with their owner. Revoke the test route
and private credentials. Check for listener, process, task and queue leaks,
then exercise an existing authenticated client and a fresh one. Never
retry an unsafe operation solely because the connection ended. Keep the
incumbent path authoritative until Atrium passes its own review.
