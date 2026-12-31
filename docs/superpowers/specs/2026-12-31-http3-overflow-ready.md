# Dispatch a second ready operation immediately

The [pinned descriptor comparison](2026-12-31-http3-overflow-descriptor.md)
saved CPU but did not solve the tail. The ordinary reader begins
independent operations as capacity permits. The checked queue starts
a second burst only after it sees 5 ms without progress. Test whether
removing that scheduling delay improves completion.

Keep the original two shared pool slots, file checks, pinned descriptors,
64 KiB ticket, 56 shared requests, eight dedicated workers, no read-ahead
and cleanup ownership. Permit an additional worker immediately when
another demand arrives. Whenever a worker returns, check for any pending
demand to avoid leaving it behind a slow operation.

Repeat the [three-arm design](2026-12-31-http3-queued-overflow.md),
using ordinary, previously delayed
(`92d85575b0d00b34d6fc3f04ff69aba4dcca9606`) and immediately
dispatched overflow reads. Require both H2 large p95 completion upper
limits below 1 against delayed scheduling. Against ordinary use a
rate lower limit of 0.95 and CPU and p95 upper limits of 1.10.
Preserve all failures, account for all work, document every uncertainty
and keep the experiment off by default.
