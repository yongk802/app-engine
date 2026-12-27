# Eager managed producers and public send queues

This bounded follow-up to [managed backpressure](../../transport/http3-backpressure.md)
runs inside the same networkless Linux verifier. It changes no launch
defaults. P04 still requires 256 KiB per exchange and 16 MiB across the
adapter. This experiment cannot qualify arbitrary application memory or
all provider allocations.

## Paired experiment

One fixed producer eagerly builds 3 MiB regardless of downstream demand.
In the inline control it offers the complete object in one ASGI send.
Record how many bytes the pending call retains, separately from bytes
outstanding on the existing private credit path. A small credit window
alone cannot rule out a large retained argument.

In the second arm, a disposable child with a fixed resource budget writes
the same bytes into a blocking Linux pipe. Its only output is stdout.
The parent admits at most eight such exchanges without waiting, requires
a kernel-reported 16 KiB pipe, and reserves private credit before a read
of at most 16 KiB. The pipe uses 16 KiB of the existing 96 KiB per-exchange
headroom. The worker receives no stream acknowledgements or credentials.
Do not attribute an application allocation to the adapter or erase it
from the report. Keep worker address space, resident pages, pipe content
and outstanding private payload separate. A process cap here provides
resource containment for a fixed test child. It cannot secure arbitrary
untrusted code.

Run three complete matched trials with the signed H2 player and H3 owner,
the existing verified chain and private TLS, dedicated MCP gateway and
every 200th UDP datagram dropped independently per direction. Each arm
holds four responses per protocol after 4 KiB reads. Confirm an unchanged
producer position for at least 750 ms. Check independent short requests
on both lanes and deterministic refusal beyond eight. Cancel two streams per
lane, resume two per lane, verify full length and SHA-256, then confirm
reclaimed workers and successful requests. Report time through observed
cancellation, without claiming a percentile. Retain failed attempts.

Run the existing slow-reader, duplex, capacity and mixed traffic checks.
Use short diagnostic runs for this new boundary. These runs do not
replace the prior five plus thirty minute sustained result. Preserve
one disabled-profile rollback. Omit the new verifier flag and build
without the new observer option to restore the previous lab.

## Provider observations

Use opt-in version-checked build overlays. Observe Go HTTP/2 DATA held
by the handler during scheduling and write completion, QUIC stream
writes pending packetization, the next staged frame, outstanding and
retransmitted stream data, and the QUIC connection send queue through
the UDP write. Keep wire bytes separate from STREAM payload and
never sum unrelated high-water marks. Require real activity, coverage,
plausible counters and zero live occupancy after shutdown. Record
both connection and per-stream ownership. Missing evidence fails the
specific observation. Even successful observations leave full P04 open
for other applications, simultaneous combined ownership, provider
internals and outer MCP staging.

## Receiver sensitivity

In a separate follow-up to the 32 KiB slow-reader runs, repeat both
eager arms with a 1 MiB receive window per client stream and 8 MiB per
client connection. Keep the app, edge and loss policy fixed. Require
each blocked producer to have sent at least 1 MiB to demonstrate that
the larger receive allowance took effect. Preserve the same absolute
queue checks and any failure. Report the result separately from the
three matched trials. No production flow control value changes.

The first wide probe on `54750f4` failed. Six slots had waited for
private credit but had yet to offer one full peer window. Retain that
outcome. On the synchronized build require all eight to reach the
declared window, record that first qualifying sample and settle once
for 350 ms as in the original slow-reader probe. Take exactly one
before and after pair over the same measured pause. Any movement
during that pause still fails. Repeat both window sizes and rollback
on that build. Separately report staged, outstanding and retransmitted
STREAM bytes without the pending write's borrowed slice. Compare this
subset against headroom remaining after the pipe reservation.
