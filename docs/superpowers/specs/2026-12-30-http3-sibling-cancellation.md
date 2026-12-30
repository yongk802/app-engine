# Sibling stream cancellation and fresh reconnect

This lab plan covers the loopback portion of Q-R02 and the client part
of Q-R03. Keep the [frozen criteria](../../transport/acceptance-gates.v1.json)
in force. A smoke run of two trials can debug the fixture. Only a complete
200-observation run per profile can supply timing evidence. Keep incomplete
runs and all misses. No deployment, system routing changes or advertisement
outside the temporary lab.

Use a clean macOS ARM64 checkout, verified Go 1.27.2 binaries built from that
revision and the strict hybrid lab environment. Start one owner, one approved
synthetic managed child and one lease per block. Collect five consecutive
blocks of 40 trials per profile. This pre-measurement refinement gives
every stream an upper bound on its cleanup time. Test Uvicorn H1, the
optional ASGI adapter over H1, and Go with H1, H2 and H3. H1 overlaps on
separate connections. The multiplexed cases must share one live transport
connection. Each client verifies response protocol and, on HTTPS, verifies
the test CA, TLS 1.3, negotiated ALPN and hybrid group.

1. On a fresh client verify the authorized child. Begin an SSE response
   of 200 events at 25 ms and its eight-event sibling at 15 ms. Parse each
   first event and check the sibling probe while it is streaming.
2. Start a Go monotonic timer immediately before cancelling the first
   request context and closing its body. Stop only after reading a valid
   upstream cancellation receipt. Record the full upper bound per trial.
   The additional delay includes body close, polling, scheduling and one
   verified response. Its exact contribution is unknown. Keep the poll
   count, producer event count and whether the child recorded sibling
   completion after cancellation. Do not subtract overhead or subtract
   clocks on different machines.
3. Require all eight sibling events in sequence, exact bytes, EOF and
   upstream completion. Require the upstream completion timestamp to follow
   the cancellation observation on the same child clock. Earlier or tied
   completion leaves overlap unproved. Retain the rows and block the run.
   Require the same child on the same lease after
   every trial. Finish all observations before requesting lease release.
   Report nearest-rank P95 of all 200 upper bounds against 100 ms.
4. Exercise a client-side interruption by closing the old connection
   and gating new dials locally. Verify the gate refused a request,
   then start the reconnect clock at restoration. Require a new verified
   connection, current authorization and the original child within two
   seconds. This tests client loss and restoration on loopback. It makes
   no claim about a real carrier or preserved QUIC connection.
5. For each block, start a second clock before starting the client.
   Time release through invalidation, stopped launch, engine shutdown,
   process exits, final active counters and listener cleanup. Allow at
   most ten seconds from before the client starts through final cleanup.
   Preserve the release-only duration separately. Persist no tokens, paths, raw probe
   names or process identifiers. Require no leaked lease or live resource.

No impairment is applied here. The frozen primary-loss experiment is
outside the current owner limit. Keep its 250 ms gate unresolved.
No other platform can inherit these measurements. Go stays off.
