# Bounded terminal diagnostics before lifespan acknowledgement

Linux returned a successful Uvicorn shutdown and released the managed
child in the default Q-O01 profile, but the private process log contained
only runtime_ready and draining. Uvicorn can restore and raise SIGTERM
once the application signals shutdown. An asynchronous diagnostic writer
that is joined only after the send can lose its final snapshot.

With diagnostics enabled, submit the terminal application snapshot and
wait for the existing bounded writer before notifying the server of
completion or failure. Keep one writer, one deadline and at most one
finish. Preserve message identity and exceptions, including cancellation.
A full pipe cannot block the event loop. This record describes the
application lifecycle. Require exit, process ownership, port checks and
the original wall-clock deadlines independently. Timed-out or missing
diagnostics still fail verification.

Use a deterministic send-boundary regression, the existing full-pipe test,
a fresh macOS build and a sealed Linux rehearsal. Omit the diagnostics
flag for the existing uninstrumented path. Reverting the ordering change
restores the previous observer and leaves qualification blocked.
