# Verify the fixed periodic reader against the original P04 criteria

Continue atrium-yzhv0r.15 from the [gateway study](../../transport/http3-mcp-queues.md).
The requested decision concerns measurement suitability. Keep the
[acceptance policy](../../transport/acceptance-gates.v1.json), production
runtime and original reader unchanged. No release or switch of defaults.

## Measurement plan

Use fresh, offline, loopback-only four-CPU Linux guests. Rebuild both
executables from clean standalone `c083d3a9188dcbe2259b74eac29bfee816ea240a`.
Match the prior binary digests, boot inputs, TLS identity, dedicated mTLS
gateway, TCP_NODELAY, isolated CPU placement, workload, limits and
one dropped QUIC packet in 200 per direction. Use one guest at a time.
Keep optimized ledger publication and the exact managed socket probes
enabled throughout. The original `ss` reader runs in **every** guest,
including all pressure phases. Only the sustained fixed survey is varied
in the managed comparison.

| Profile | Original reader | Additional fixed survey | Authenticated MCP during load |
| --- | --- | --- | --- |
| A | 487 ms after each scan | Off | No |
| B | Same | Every 20,291,667 ns | No |
| C | Same | Same as B | One ordinary listing per second |
| D | Same | Same as B | As C with every fourth body padded to 144 KiB |

Run 2+20 second preflights A, B, C, D and validate each before the next.
Run 300+1,800 seconds per sustained guest in order A1, B1, B2, A2, C, D.
The two managed pairs reverse order to bracket ordinary drift. The MCP
runs check applicability to the previous small and large profiles without
the additional synchronous callbacks. Compare cost within managed pairs.
Never use evidence from another guest to fill a missing window.

Retain every attempt. One immediate identical repeat for a pre-dispatch
miss or absent exact-sample coverage is diagnostic only. Keep first pairs
and their failures. Investigate any other unexpected failure before
proceeding. A known failure of the old periodic reader is a control
result. A failed security, queue-limit or integrity check is a blocker.

## Frozen scoring

Score both sustained data streams through the original
[measurement](../../../scripts/summarize_http3_joint_memory.py) and
[eligibility checks](../../../scripts/http3_joint_accounting.py).
Use the same covered, valid, positive private backlog in **each** of
six 300-second windows and at least one fully paired sample across the
run required by [long_checks](../../../scripts/summarize_http3_dispatch.py).
Require the original one-second endpoint coverage, maximum five-second
gap and stable active coverage in each window. Use actual unread or
unsent private data. Waiting for acknowledgements earns no credit.

For the fixed measurement require the existing nonempty TCP and UDP
calibration and ordered bounded evidence, both ledger snapshots, stable
revisions and no socket races. Keep adverse evidence from every available
reading, including incomplete scans. Separately require all seven managed
endpoints and no overlap with exact probe intervals for credited samples.
As an additional independence check, exclude every bracket touching an
old scan too, include only brackets wholly inside one measured window,
and require six positive windows and a pair again. Report per-window
paired counts even though the original rule needs only one overall.
Check the correspondence of the two representations at common unchanged
ledger revisions. Keep worker RSS independent of the compact queue table.
Use negative controls to detect false positives and changed criteria.

Run the unchanged common workload, placement, authentication, 16-request
admission, cancellation, overload, memory, kernel, provider, pressure,
delivery and cleanup checks. Require 262,144 bytes per stream and
16,777,216 total for the managed budget. Compare first and last
five-minute RSS medians per role and summed with the larger of 10 MiB
and 5% growth. Require all common checks and the extra MCP checks where
applicable. A reader verdict, a shared workload verdict, a control
result and overall release qualification are distinct decisions.

## Evidence and rollback

Record source and binary identity, private metadata digests, parameters,
per-attempt outcomes, overhead and disqualifications. Independently
recount from the exported numbers and repeat the complete offline replay.
Retain the original `joint_measurement` result in each guest. Exclude
credentials, names, bodies and console output. Omit `--queue-periodic`
for the managed control and omit all lab options to leave Go off.
Track the run sequence, owners, findings and test evidence in Beads.
