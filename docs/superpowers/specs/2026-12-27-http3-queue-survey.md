# Independent full-socket observation at active queue levels

The [mutation study](2026-12-27-http3-queue-changes.md) has separate
whole-namespace and one-socket evidence. In its first short run 132 stable
whole scans agreed with all captured revisions and levels. A direct
read-readiness probe saw three qualifying one-socket observations during
the 20 s measured workload. That callback precedes the read it measures.
It can prolong that socket's backlog. It cannot establish the state of
all other sockets.

If the original measurement still lacks full coverage, run a separate
diagnostic on the same fixed sustained profile. Keep the original scanner
and tests. Never replace a previous failed interval or pool trials. Make
no changes to transport code, limits, cancellation policy, loss or routing.

## Method

Use another reader on the sampler CPU, independent of server and client
callbacks. Use a fresh file description. Copy the same mutation table,
read the complete IPv4 TCP established and UDP dumps with socket memory
and TCP_INFO, read the namespace counters, and take the second copy.
Neither copy may block a writer during any kernel read. Defer socket
decoding, grouping and formatting until after the second copy. Check
nonempty queues against the old diagnostic reader and ss before load.
Verify multipart completion, type, sequence and kernel origin. Never
export raw kernel messages, private tags or endpoints.

Attempt a regular full scan approximately every 400 ms. Check the table
about every 5 ms with an interval distinct from the traffic periods.
Take an extra scan when there are live adapter charges and active
provider bytes at the first read. Choose before looking at any socket.
Record skipped ticks, contention, no activity, incomplete observations
and every collected result. Cap output and processing. Fail on truncation,
malformed data or unexplained losses. This activity-triggered series
cannot estimate prevalence or ordinary overhead.

## Evaluation

Start with a smoke run. Only continue to a full diagnostic if calibration,
the short workload and accounting are sound. Evaluate unchanged whole
observations with the original validity, counterexample, gap, six
five-minute windows, private unread or unsent bytes, simultaneous
activity and fully paired criteria. Apply the additional mutation
counter including managed read and write buffers when deciding stability.
Include failed brackets in the report. The independent series can give
additional evidence. It cannot erase failures in the matched study, grant
a release or certify allocations that were never observable. Omitting the
survey option removes this reader. Go stays off by default.
