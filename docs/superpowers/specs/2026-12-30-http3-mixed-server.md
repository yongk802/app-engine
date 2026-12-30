# Private mixed diagnostic server, 30 December 2026

Use one foreground Python process in a disposable Alpine PID namespace,
with the benchmark virtual environment, UID 65534, zero effective
capabilities and only loopback. The shaper is outside this process and
its PID namespace. The host runner verifies the pinned archive, binary and
identity before invoking the server on the main thread.

```python
with http3_mixed_server.serve(arm, source, root, binary, identity) as (port, pids):
    # The runner verifies the treatment before driving the diagnostic.
    ...
```

Supply absolute paths. The empty scratch directory must be private and owned
by the guest. The identity directory contains `ca.pem`, `server.pem` and
`server.key` for 127.0.0.1. Keep its path free of nginx metacharacters.
Use the same synthetic managed app, legacy process mode and approval flow
for all three arms.

| Arm | Server roles |
|---|---|
| `nginx_h2` | Foreground nginx with HTTP/2 and TLS 1.3, forwarding HTTP/1.1 to pinned Uvicorn |
| `caddy_h3` | Caddy with HTTP/3, disabled admin and configuration persistence, forwarding HTTP/1.1 to pinned Uvicorn |
| `go_h3` | Integrated launcher with its supervised Go child, HTTP/3 and authenticated private TLS backhaul |

The fixture checks the server UID, parent and session, matches listener
inodes to each process and exposes only the loopback frontend port and
the `engine` and `edge` PIDs to the caller. The client checks actual
negotiation. Engine readiness has a 15-second deadline and frontend
listeners a further six seconds. Cleanup stops the control proxy before
the engine. The direct owners have five and eight seconds respectively,
with a two-second forced reap on timeout. A forced stop fails the run.

The caller must have no other children. The namespace init or temporary
Linux child subreaper collects any separately launched app or Go orphan.
Only confirmed unreaped children matching the private app directory or
Go executable can receive a signal. An unexpected orphan fails the run
even after successful removal. Retirement is bounded to four seconds.
Logs stay in anonymous guest scratch files. The server establishes no
performance or qualification verdict. Go remains opt-in.
