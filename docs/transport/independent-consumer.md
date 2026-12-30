# Independent FastAPI consumer

The [Q-L02 integration check](qualification-plan.md#recovery-interop-and-rollback)
uses a [separate counter service](../../scripts/transport-consumer/consumer.py)
and the [versioned ASGI boundary](asgi-boundary.md). The
[offline builder](../../scripts/transport-consumer/build.py) compiles the
sources for validation and writes a deterministic Python zip application.
Its three entries contain the consumer, the candidate's unchanged
`app_engine/transport.py` and an empty package initializer that preserves
the public import path. The fixture checks that the imported helper came
from the archive and that no other App Engine modules were imported.

## Incremental adoption

1. Keep the existing FastAPI callable, lifespan, routes, authentication
   and application state. Choose a single producer at the ASGI entry point.
   With an ordinary ASGI provider, pass `transport.wrap_asgi(app, observe=callback)`
   to Uvicorn. Omit the optional callback when no accounting is needed.
   A provider already supplying the extension can serve the application directly.
2. At the point of use, call `transport.read_context(request.scope)`.
   Validate the required version and capabilities before relying on an
   assertion. Ordinary routes can retain their existing policy when the context
   is absent. Refuse an operation that requires an unavailable verified peer.
   The fixture's own in-memory credential controls access. Client headers
   cannot supply transport identity or replace the generated request ID.
3. Keep the observer synchronous and bounded. Match the route's request
   ID to the completed exchange in memory. Do not retain IDs, credentials
   or bodies in results. A terminal send return records an ASGI boundary
   observation. It does not establish delivery. Keep committed effects and
   resource cleanup under application control when a client goes away.
4. To roll back, pass the original FastAPI callable directly and keep any
   policy requiring verified context fail-closed. The fixture itself requires
   the selected adapter for its assertions. It makes no production changes.

## Reproduction

Use a POSIX checkout with LF sources, local hard links, Unix sockets and a
preprovisioned `.venv` matching [the dependency lock](../../uv.lock). Run
from the repository root. The client uses HTTPX over private Unix IPC
with a real Uvicorn HTTP/1.1 server. No IP listener, DNS, package fetch,
App Engine service or second repository is needed.

```bash
(
    set -eu
    root=$PWD
    work=$(nice -n 18 mktemp -d "$root/scripts/transport-consumer/check.XXXXXXXX")
    trap 'nice -n 18 rm -f "$work/consumer.pyz"; nice -n 18 rmdir "$work"' EXIT
    cd "$work"
    nice -n 18 "$root/.venv/bin/python" -I -B "$root/scripts/transport-consumer/build.py" consumer.pyz
    nice -n 18 "$root/.venv/bin/python" -I -B consumer.pyz
)
nice -n 18 .venv/bin/python -B -m pytest -q -p no:cacheprovider -o asyncio_default_fixture_loop_scope=function tests/test_transport_consumer.py
```

Require successful exits, `BUILT` and `PASS` JSON records with the same
artifact digest, and four passing [tests](../../tests/test_transport_consumer.py).
The tests compare two builds byte for byte, check the archive contents,
exercise startup refusal before event loop creation, verify safe failure
and retry of an incomplete build, and run the consumer from a long path
after removing its isolated input tree. The builder links only a complete
archive to an unused target name. No existing file is replaced.

## Observed fixture evidence

The candidate helper came from `60731af230feb3bcbc82aa1994a3aac3d877a509`.
The content hashes below identify the initial fixture at
`2a227bf86fb0c5961949ec80070102843de3324a`. Both commands exited
zero. The initial focused suite reported
`3 passed in 1.64s`.

| Input or output | SHA-256 |
| --- | --- |
| Builder | `1a6e7b2ee27cead485e95cd82ff013e67b7fe16cf5e9c0ffd6617866b2096c36` |
| Consumer | `5626528080a473f7aced22b08493096f8225776f4fd3e2f77472c46c4bb8e607` |
| Public helper | `25aefde418cf7401ae48e7e8c9aea355383b11e30cd0dc7cc4fa58bc710bcb19` |
| Zip application | `e12741e07d111d34330fa2c2d115da777f9e9e187bb9878d549ed62a2bf47507` |

Python 3.12.15 ran FastAPI 0.163.2, Starlette 1.10.0, Uvicorn 0.54.0,
h11 0.16.0, HTTPX 0.28.1, httpcore 1.0.9 and AnyIO 4.16.0. The selected
producer emitted context `1.0`. Local synthetic scopes verified that a
missing extension returns `None`, additive `1.2` is readable, `2.0` raises
`UnsupportedContextVersion` and malformed `1.00` raises
`InvalidTransportContext`. A duplicate producer was refused before dispatch
or body I/O.

The following rows are in observation order. Byte counts are ASGI body
bytes. Active counts are sampled at scope entry.

| Exchange | HTTP status | Request bytes | Response bytes | Active | Outcome |
| --- | ---: | ---: | ---: | ---: | --- |
| refusal | 403 | 0 | 22 | 1 | `terminal_send_returned` |
| initial | 200 | 15 | 13 | 1 | `terminal_send_returned` |
| sibling | 200 | 15 | 13 | 2 | `terminal_send_returned` |
| stream | 200 | 0 | 13 | 1 | `peer_lost` |
| followup | 200 | 15 | 13 | 1 | `terminal_send_returned` |

The client received one complete event, completed a sibling update while
the stream remained open, then closed the response. The producer saw
one cancellation and ran cleanup once before the authorized follow-up.
The three successful JSON updates preserved the counter across cancellation.
All five distinct request IDs matched their observations. Connection, stream,
peer and deadline assertions were absent. Lifespan started and closed once.
No Uvicorn tasks, connections or fixture socket remained.

This covers the independent reuse check on local POSIX IPC. It makes no
claim about native Windows IPC, HTTP/3, TLS, network cancellation latency
or any other qualification cell.

## Reviewed build

The [initial repeat](../../benchmarks/results/2026-12-30-readiness/consumer-2a227bf.json)
and the [reviewed run](../../benchmarks/results/2026-12-30-readiness/consumer-7b41342.json)
each built two byte-identical copies from a clean checkout. Revision
`7b413424441f00811da590eb929c968f5c0dc42e` moves version refusal before
event loop creation and atomically publishes the completed archive.
The new artifact SHA-256 is
`a3cfbc0823131633a1ed3ea8c539f23423522dc2e1eeca9f5d1c2a976545c2a4`.
CPython 3.12.15 and 3.15.2 each ran this same archive over Unix IPC.
Both observed the five exchanges above, one cancelled producer, one cleanup
and zero remaining server tasks and connections. All [four focused tests](../../benchmarks/results/2026-12-30-readiness/consumer-tests-7b41342.json)
passed. The imported public helper hash was unchanged.

## Package identity

The [packaged ASGI comparison](../../benchmarks/results/2026-12-30-readiness/asgi-package-e9502dd.json)
links the reviewed consumer to the [Go 1.27.5 package](http3-packaged-lab.md).
Rebuilding the consumer from clean `e9502dd` reproduced the complete
reviewed zip application. The uncompressed bytes of `app_engine/transport.py`
matched across that archive, the application wheel and the staged and
checked-out sources. The staged manifest and the earlier review both name
the same SHA-256,
`25aefde418cf7401ae48e7e8c9aea355383b11e30cd0dc7cc4fa58bc710bcb19`.
To check a reproduction, run the builder above, verify the wheel and
consumer digests against their receipts, then compare that member with
`unzip -p` in each archive. This evidence covers reuse of the ASGI helper.
The independent fixture does not run the Go edge.
