# Isolate the cost of producing a static response

The [H3 delivery comparison](../../transport/http3-delivery-linux.md)
found substantial CPU in both serving processes. The Python file
response performs multiple worker-pool dispatches for every transfer.
Isolate the cost of scheduling those reads before changing server
code. A CPU signal in this test can justify a controlled experiment.
It cannot establish a network gain.

## Local microprofile

Use the same Apple M4 Max and pinned Python environment as the
[conventional comparison](2026-12-31-http3-delivery-controls.md).
No listeners or client. A private, freshly written 1 MiB synthetic
file is the only payload. Exercise the installed Starlette FileResponse
including ASGI 2.3 disconnect handling, stat, open, reads and close.
Use an in-memory sink that checks all bytes and response framing and
yields to the loop once per write. Include that sink in measured CPU.
No disk caching policy changes. Never do file reads on the event loop.

Compare the ordinary reader, a standard asyncio executor dispatch for
each read, and a single worker that waits for the consumer to request
each read. Preserve the 64 KiB chunk and zero read-ahead. Use one
private executor of four threads for the two experimental readers.
Keep the same file-opening and cleanup code in all arms. Use all six
orders of the three arms twice, four concurrent workers, four untimed
primes and 128 timed responses per arm per block. Record CPU with the
process clock and wall time with the monotonic clock, throughput, first
body and completion p50, and all timing arrays. No p95 or p99 claims.

Verify method engagement, exact bytes, request count and cleanup.
Retain partial work and stop on error. Compare median paired ratios
with 10,000 bootstrap draws and seed 20261222 over twelve blocks.
Only consider a new reader for further study when CPU and throughput
intervals both favor it over ordinary dispatch. If both pass prefer
the simpler option unless the other has lower measured CPU with the
entire paired interval below one. Any subsequent server experiment
needs a separate design, independent opt-in, a hard capacity bound,
cancellation checks and the full existing security boundary. No cache,
enlarged buffers, shared credentials or new public routes.
