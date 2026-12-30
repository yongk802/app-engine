# Offline cost of account lookup and upload receipt

Predeclared December 30, 2026 for the .27 investigation. This is a local
CPU diagnostic. Go stays default-off and release stays BLOCKED. These
measurements cannot replace paired guest evidence or qualify P04.

## Scope and attribution

The [client](../../../scripts/http3-edge/cmd/resource-client/main.go)
schedules one short every 100 ms and one 1 MiB upload every five seconds
on each of two lanes. Use one unpaced five-second offer count per cycle.
The [resource fixture](../../../scripts/verify_http3_resource_policy.py)
authorizes an owner and a player with one app in common. The additional
capacity identities arrive after sustained work. SSE replacements are
completion-driven, so omit them and report the fixed-offer subset only.

* Measure 102 alternating calls to the actual `Accounts.resolve` per
  cycle, with the ordinary account transaction, file lock and JSON file.
  Use fresh disposable state containing two synthetic holders. Only
  session timestamps vary to avoid expiry and renewal. Normalize that
  ten-digit field in the fixture tag. Confirm both identities, app grants
  and unchanged bytes. The cold pair includes the first lock creation.
  No sign-in, real credentials, account edits or service process.
* One pass models the lookup count for the original collector's entry
  check. The later engine also performs a dispatch check. Report one
  lookup at a time. Do not attribute that added check to earlier misses
  or treat the count as observed guest dispatches.
* Feed two fixed 1 MiB uploads through Starlette's request stream, first
  as a plain control and separately through the actual `RequestLimits`
  middleware. Alternate control order by pair number. Both paths validate
  full delivery. The 64 synthetic 16 KiB chunks use the private
  [credit quantum](../../../scripts/http3-edge/credits.go). Real ASGI
  segmentation and read waits can differ.
* After timing, count stage calls in a separate cycle using a temporary
  Python call observer. Collect only counts for the named synchronous
  functions, never frame arguments, contents, addresses or trace logs.
  Keep these observations separate from the uninstrumented cost.

## Measurement and comparison

Use the same locked interpreter, harness, fixture, cycle count and
workload sources at each clean committed revision. The harness records
actual Git HEAD, input hashes and interpreter and Starlette versions.
Reject source drift. Never substitute an operator label for the revision.
Run the following command at each revision for pair 1, then repeat for
pairs 2 through 6. For odd pairs run baseline then candidate and reverse
that order for even pairs. Use a fresh process each time. Redirect receipts
outside the checkout.

```sh
nice -n 18 .venv/bin/python -I -B scripts/profile_request_cost.py --cycles 20 --pair 1
```

Record the first owner/player pair and first two uploads of each kind
separately. Cold means first use in this process after fixture setup.
No filesystem cache purge. Then measure warm batches with ordinary GC.
Keep thread CPU and monotonic elapsed nanoseconds, counts, and CPU per
operation. Compare each pair's warm account CPU per call, and limited
minus plain CPU per upload. Retain negative differences and every pair,
including failures. For scale, multiply the paired per-call difference
by 102 lookups or two uploads per five seconds. Report the median and
range across pairs. Never sum a plain control into a limited total.

This omits TLS, the network, contended locks, host scheduling attribution,
and response work. A smaller component cost cannot prove the cause of a
late pulse. Require matched inputs and focused correctness checks before
considering a separate guest experiment. A future candidate must keep
authorization, revalidation, replay, deadlines and byte limits intact.
