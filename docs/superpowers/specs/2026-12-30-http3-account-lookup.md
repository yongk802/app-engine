# Candidate B for the offline request cost comparison

Use the [same paired plan](2026-12-30-http3-request-profile.md) and
measure account CPU per successful lookup. The calibration observed
204 refresh calls and 102 JSON decodes for 102 lookups. Expect 102
refresh calls and the same 102 decodes. Keep the original file lock,
mutex and forced read for every outer lookup, including when the file
timestamp is unchanged. Only create the private directory if the lock
open reports a missing path. Use identical open flags and mode on retry.

Track actual nesting so nested lookups retain their conditional refresh,
including inside a transaction that skipped its own refresh. Never cache
an authorization or a file read across requests. Keep existing holder
validation. Constructing only the matched holder could accept an earlier
match despite a malformed enabled player later in the file, so defer that
change. Preserve revocation, expiry and credential rotation.

This candidate can be measured or reverted independently of the upload
change. It makes no change to the workload, provider budgets or transport
defaults and supplies no guest or release evidence.
