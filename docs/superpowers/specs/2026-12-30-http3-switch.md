# Staged source rehearsal for Q-O01

This procedure covers a local operator rehearsal of the standalone source
archive on unprivileged ARM64 Linux and macOS. It produces supporting evidence
for [Q-O01](../../transport/qualification-plan.md#recovery-interop-and-rollback)
and legacy compatibility. Go stays off by default. Release remains blocked.
No trial results are recorded here.

## Operator inputs

Prepare an empty staging directory from one reviewed source revision. Use
CPython 3.15.2 with the locked dependencies, a matching opt-in Go edge,
an HTTP/2 and HTTP/3 curl with Alt-Svc support, and nginx with the HTTP/2
module and the `http2 on` directive. Both strict Go TLS hops must negotiate
X25519MLKEM768. All binaries, dependencies and libraries must already be
installed offline. Run from the staged archive with absolute paths.

```sh
nice -n 18 "$PYTHON" -B "$SOURCE/scripts/verify_transport_switch.py" \
  --source "$SOURCE" --edge "$EDGE" --curl "$CURL" --manifest "$MANIFEST"
```

The source option defaults to the root containing this script. Supply a
trusted JSON manifest prepared independently before the rehearsal. Use
exactly these fields and lowercase hexadecimal digests.

| Field | Meaning |
| --- | --- |
| `schema` | `app-engine.switch-inputs.v1` |
| `source` | Full 40-character Git revision used for packaging |
| `edge_sha256`, `curl_sha256` | SHA-256 of each supplied executable |
| `files` | Map of relative POSIX file names to SHA-256 over unmodified file bytes |

The file map covers every file below `app_engine/`, `knowledge/` and
`scripts/`, plus `engine.py`, `launcher.html`, `model-registry.json`,
`app.schema.json`, `pyproject.toml`, `requirements.txt` and `uv.lock`.
Keep those trees free of links, bytecode and generated output. The only
optional entry at the archive root is a real `.venv` directory, whose contents
are outside this map. Extra root modules could shadow imports during
`python -m` and fail preflight. Keep the manifest, separate tools and captured
stdout outside the archive. The runner checks these bytes twice and
records the manifest digest, executable hashes, nginx identity and platform.
The staging operator establishes the manifest's authenticity, commit binding,
linked library identities, wheel installation and dependency provenance. A
curl wrapper hash covers only that wrapper.

## Frozen order

Use one fresh private fixture, no retries and numeric IPv4 loopback only.
Each process receives a restricted environment, disposable state and a new
session. Certificate and key material exists only for this fixture. Use
legacy process isolation solely for the synthetic unprivileged managed app.

| Mode | Required observation |
| --- | --- |
| Default | Start `python -B -m app_engine` without any Go controls. Require direct HTTP/1.1, no Alt-Svc or edge report, and successful same-port UDP reservation. Create a save and one scoped grant. |
| Occupied UDP | Reserve the UDP port ourselves. Require explicit UDP bind failure, no Go readiness, orderly backend shutdown and closed TCP. |
| Go TCP only | With both flags omitted, verify independent H1 and H2 requests without advertisement. Bind the unused UDP port. An H3-only request must send datagrams and time out without an HTTP response. |
| H3 without advertisement | Enable only the listener. Require verified H1, H2 and H3-only traffic, all without an advertisement. |
| Advertised H3 | Enable both controls. Require verified H1, H2 and H3, the same-port advertisement with a 60-second maximum age and exactly one unexpired H2-to-H3 cache entry. Let curl choose H3 from a copy of that cache. Preserve the original for rollback. Repeat the application checks. Request shutdown during a managed H3 event stream. |
| Conventional rollback | Remove the Go settings, start the conventional engine and restore nginx HTTPS on the same port with the original identity and `Alt-Svc: clear`. A private UDP sink must observe a cached client's attempt before verified H2 fallback. Require an empty cache, another automatic H2 request without UDP and a fresh H1 client without UDP. Recheck the applications and revoke the surviving grant, then require HTTP 401. |

The default, advertised and restored profiles each verify exact legacy static
bytes and origin denial, state capability denial, fresh process-plan approval,
scoped discovery, denial of an ungranted tool, a real managed echo and a
healthy managed session. The latter two profiles verify the original save and
use the original grant. Only the restored conventional backend sets
`APP_ENGINE_TRUST_PROXY=1`. Its loopback nginx replaces forwarded scheme and
client address and preserves the original Host. The launcher must accept
the actual browser origin, reject a changed scheme and a changed port, and
publish both app URLs with the exact external scheme, app host, port and
path. The managed session must accept its app origin and reject the launcher
origin on the same resource.

The launch script records the unchanged child server's stderr privately.
A watchdog exits only that Python child if orphaned or after 60 seconds.
The single-process child holds an exclusive file lock from startup through
exit and writes its own PID under that lock. Check the live lock and process
group leader against health, startup and the optional active owner ledger.
Require a matched lifecycle, shutdown log and empty ledger on success. On
every exit path, including interruption before health, the runner separately
checks lock release and disappearance of any recorded PID with a read-only
process query. Allow four seconds for this check after supervisor cleanup.
For active drain include the child in the original five-second deadline.
On uncertainty fail the attempt and retain a validated ledger if available
in a private temporary directory under the `app-engine-incomplete-` prefix.
The runner never signals a PID from a response, lock file or ledger.

## Time and cleanup

Use one monotonic nanosecond clock. The rollback trigger immediately precedes
termination of the owned supervisor. The existing active-drain fixture
requires one complete event and an upstream streaming observation first.
Verify all 24 events, their exact 8192-byte payloads, order, TLS, EOF, H3 trace
and supervised exit within five seconds. Require TCP refusal, UDP rebind,
released process groups, drained resource counters and returned Go buffers.
Allow at most ten seconds for each retirement, including final scratch removal
for the restored service. The negative bind case starts its clock at launch.

The rollback interval ends after both clients, saved state, authorized managed
access, session release, grant revocation and denial have succeeded. Its limit
is 120 seconds. The receipt retains strictly ordered trigger, send, EOF, exit,
release, restored readiness, cached, cleared, fresh, authorization, retirement
and removal times relative to the start of the exercise.

The output is a bounded JSON object with fixed labels, verified build metadata,
counts, relative times and individual stage statuses. Retain failed attempts.
Missing prerequisites block the run. Incomplete or inconsistent observations
cannot pass. No deployment, network impairment, public-role ingress, Linux
enforce policy, independent wheel acceptance or other provider profile is
qualified by this rehearsal.
