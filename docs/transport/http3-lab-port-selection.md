# Private HTTP/3 startup and handshake checks

An optional managed-read test run ended unsuccessfully during the
[delivery investigation](http3-delivery-confirmation.md). Its assertion
was lost in truncated output. Three, then ten logged repetitions and
three race runs passed. Later, one of five fresh logged repetitions
failed during the strict TLS case in `TestEdgeVerifiedProtocolsAndBoundedDrain`.
The readiness pipe returned EOF. These observations do not identify the
original failure with certainty.

## What failed

Forwarding the edge startup error through the test pipe exposed an
unavailable UDP listener. TCP port zero obtained a free TCP port with
no assurance that the same UDP port would be available. The explicit
failure happened twice in 1,024 strict launches. In a separate trial,
QUIC clients timed out without receiving a single packet, for both a
permitted client and a deliberately incompatible test client. No
timeout qualifies as a refusal.

The table retains the successive local Go 1.27.5 diagnostics. Each row
is a separate test command on the Mac. The optional managed-read build
was used through the first successful 1,024-case loopback row.
Columns report failed launches or exchanges. One accepted-client timeout
also had an occupied UDP port during the release check. It counts once
in the total. Short checks between these runs did not replace them.

| Configuration | Strict cases | UDP bind failed | Valid H3 timed out | Refusal timed out | Cases failed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Readiness error visible, both policies | 800 | 0 | 0 | 1 | 1 |
| Strict only | 1,024 | 2 | 0 | 2 | 4 |
| Count refusal packets and check remote alert | 1,024 | 4 | 1 | 1 | 6 |
| Reserve the server port pair together | 1,024 | 0 | 1 | 1 | 2 |
| Also count both clients' socket and packet events | 1,024 | 0 | 1 | 2 | 3 |
| Explicit local clients, managed-read build | 1,024 | 0 | 0 | 0 | 0 |
| Explicit local clients, static and identity build | 1,024 | 0 | 0 | 0 | 0 |
| Explicit local clients, ordinary build | 1,024 | 0 | 0 | 0 | 0 |

In the first row another 800 compatibility launches succeeded. In the
last failing row the incompatible clients sent seven packets apiece
and the compatible client sent eight. Each received zero, including
zero Retry packets. The wildcard client source port matched the
server port in one case. It differed in the other two. Their precise
routing failure remains unexplained. No packet bodies, addresses or
session secrets are needed for these counts.

## Changes and rollback

- [Bind both protocols](../../scripts/http3-edge/listen_pair.go)
  before sending the one private readiness request. On IPv4 loopback
  port zero only, release the unused TCP socket and try another port
  if the UDP bind returns `EADDRINUSE`. Limit selection to eight choices.
  An occupied configured port or a different error fails immediately.
  No application dispatch is retried. TCP-only operation binds no UDP.
- [Test the limit](../../scripts/http3-edge/listen_pair_test.go) with
  an injected collision, repeated collisions, unrelated errors and real
  occupied loopback sockets. Verify TCP release after failed selection.
- [Bind synthetic clients](../../scripts/http3-edge/refusal_test.go)
  to their own IPv4 loopback sockets, matching the existing timed H3
  client. Keep the original deadlines, live TLS, H3 negotiation and
  bounded drain. Require a remote QUIC crypto error carrying TLS alert
  40 for the incompatible H3 client. A local error, timeout, unrelated
  alert or duplicate socket tuple fails the test.

The source-address correction applies to Go test clients. It does
not establish interoperability for arbitrary operating-system clients.
The timed Linux and Mac results remain tied to `0079c1d`. The later
listener change earns no performance credit. The default profile stays
conventional. To revert the listener choice, use the prior private build
with a single port choice or leave the Go lab disabled.

On the revised tests a further full managed-read run, 150 private-wire
repetitions, five full managed-read repetitions and three full managed
race runs passed. The ordinary, static, metered and CPU test configurations
passed the race detector. The offline Python evidence and lab suite had
212 passes in the registered Python 3.15.2 environment and 211 passes
plus one skip on Python 3.12, which lacks the TLS group selection API.
Both environments raised the existing Starlette test client warning.

## Repeat locally

From `scripts/http3-edge` with the pinned toolchain and module cache,
run the following on the private machine. The tests use synthetic
loopback fixtures and isolated certificate fixtures.

```sh
go test -mod=readonly -count=30 -run '^TestBindFrontend' .
for tags in '' appengine_readreuse appengine_staticbatch,appengine_staticlease,appengine_h3identity
do
    go test -mod=readonly -count=1024 -tags="$tags" \
        -run '^TestEdgeVerifiedProtocolsAndBoundedDrain$/^tls-hybrid-required$' .
done
```
