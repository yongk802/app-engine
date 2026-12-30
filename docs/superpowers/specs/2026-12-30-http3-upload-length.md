# Candidate A for the offline request cost comparison

Use the [unchanged harness and paired plan](2026-12-30-http3-request-profile.md).
The calibration counted 128 length checks on two synthetic 64-chunk uploads.
Check the immutable request length at first authorized consumption and expect
two checks for the same workload. If validation fails, repeat the same refusal
on a subsequent receive without reading the body. Keep the deadline anchored
at entry, charge every actual byte and preserve post-body disconnect handling.
An authorization refusal before consumption must still win.

Compare limited minus plain upload CPU per operation, retaining the first
pair separately. This candidate contains no account, client, TLS, queue or
default changes. Revert this commit independently if checks or evidence fail.
No guest or release claim follows from an offline comparison.
