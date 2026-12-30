# Separate guest and host timer stalls

This supplemental investigation follows a 2.50 s and a 4.56 s late
host pulse while collecting the first isolated control. It uses
existing data only. The [predeclared comparison](2026-12-30-http3-client-placement-design.md)
and all original verdicts remain unchanged.

For both complete cohorts classify every measured short by scheduled
time. Include all outcomes. Reuse the prior timer context from 1 s
before wake to 200 ms after it. Count a late observation at 100 ms,
the short dispatch interval. Report unobserved windows separately.
Tabulate by timer for the host, guest sampler and engine loop. Windows
can overlap and neighboring offers are dependent. Use counts, never
assume that a busy window delayed an individual request.

For a late engine pulse compare the delta of thread CPU time with
elapsed time since the prior callback. Neither a low ratio nor a
runnable delay identifies the physical host as the cause. For
host-timer lateness of 100 ms or more, map the interval between due
time and the actual wake to the guest clock using the two original
calibrations. Count scheduled short offers and verified worker completions
strictly inside the interval, excluding both margins by at least 5 ms or
the larger endpoint clock uncertainty, whichever is greater. A positive
count demonstrates continuing guest work within that estimated window.
It cannot exclude a shorter interruption. Keep calibration uncertainty,
interpolated times, totals and the longest observed host gap per guest.
Report missing observations rather than treating them as no delay.
