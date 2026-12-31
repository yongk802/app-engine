# Late empty request accounting

[The first timing run](../../../benchmarks/results/http3-static-delivery/linux-attempt-1/)
of the [Linux delivery study](2026-12-31-http3-delivery-guest.md)
stopped in block 7. Its first six blocks and incomplete seventh remain
separate. All of the combined arm's 520 large responses passed the
client checks, including primes. The private pool counted 9 new and
510 reused leases. The last transaction's route cannot be reconstructed
from those counters. The run remains failed.

One possible path is a delayed FIN or delayed scheduling of the first
read. The bounded probe must still leave the read on a fresh private
connection in that case. Reproduce the missing classification with a
held read, verify the fresh dispatch, and separately exercise a byte,
a trailer, a read failure and cancellation. Do not extend the deadline,
retry, change policy or infer a fallback from a count difference.

Repeat the entire unchanged six-arm probe and 12-block timing design
from a single new clean commit. The probe still demands 100% eligibility
and full private meter reconciliation. In timing, require exactly one
route per large response on lease builds. The only additional recognized
route is an explicitly counted, successful fresh mTLS dispatch after
the original two-millisecond probe expired and the original stream
actually delivered a clean, trailer-free empty FIN. An uncertain or
missing decision still stops the run. Charge every fallback and retain
its count. Count only actual lease hits as reuse. Require warm reuse
and prohibit any fresh-frontend hits. Record any difference from full
enrollment. No other criterion changes. Timing uses no delivery meter.
Keep the first run and second run separate, including any failures.
No deployment or qualification credit.
