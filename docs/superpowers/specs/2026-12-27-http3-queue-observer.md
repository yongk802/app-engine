# Private queue observation diagnostic

The first enabled run under the [matched plan](2026-12-27-http3-private-tcp-design.md)
delivered all measured offers but failed the joint measurement requirement.
All 897 kernel scans with private unread or unsent bytes fell inside
moving intervals. Keep this failure in the report. Never infer a stable
total from those scans or count sent bytes awaiting an ACK as a backlog.

After all four fixed runs and both cancellation controls, try a shorter
measurement bracket. In the offline guest only, replace the two per-scan
ss subprocesses with the corresponding Linux socket diagnostic reads.
Keep the two complete sets of replies from all providers, mutation counts,
network counters, hop definitions, 487 ms sustained and 41 ms pressure
intervals and every original check. Keep the separate regular ss resource
samples. Fail on truncation, interrupted dumps or missing fields. Require
agreement with ss on both ends of a paused loopback TCP transfer with
actual unread and unsent bytes and a UDP socket with queued data.

If the 22-second smoke run validates the reader and shortens the median
bracket, repeat the unchanged enabled workload for 5 + 30 minutes in a
new dedicated guest. Assess it separately. Reporting this diagnostic
cannot turn an earlier failed check into a pass. If the shorter bracket
does not provide simultaneous evidence, keep the gap open. Do not slow
or pause the measured requests to create a passing observation.

## Interrupted reader run

The first sustained diagnostic stopped during warm-up. The joint
observer raised a ValueError and the cleanup path re-awaited the same
exception, losing the original frame. Keep its raw files and count the
attempt as incomplete. Fix that traceback loss and repeat the smoke
check and full diagnostic on a clean revision. Retain the reader and
every measurement check. Stop on incomplete observations. Report a
repeat attempt separately and leave the first exception unattributed
unless independent evidence identifies its source.
