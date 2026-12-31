# Chromium launcher on the exact packaged server

Run one additional application-level check after the identity-only browser
probe. Use the same [isolated public-chain setup](../../transport/http3-packaged-lab.md#reproduce-the-default-profile-checks)
with an extra read-only harness. Verify the checked package, image, edge and
source file hashes before and after the exercise. Do not install a CA,
override certificate errors, force QUIC, use a real account or share the
browser profile. Limit the run to the disposable network namespace with
only loopback. Use the separate mTLS gateway and the staged engine. Preserve
all attempted receipts. Stop and dispose of the lab on any failed stage.

Create two synthetic static app manifests. Keep the default subdomain
layout. Give a local fixture player access to one, the fixture owner to
both. Use separate Chromium contexts and real sign-in forms. Require
Secure, HttpOnly cookies, the expected visible buttons, a matching
authenticated catalog with separate application origins and an authorization
refusal after sign-out. The approved certificate covers the launcher host
only. Never follow the app URLs, record a URL fragment or collapse the
origins. Use the separate conventional browser tests and protocol client for
actual app content, saves and restart coverage. Those independent tests
cannot establish an H3 iframe result.

1. Run the existing conventional HTTPS configuration and require H2.
   Sign out both accounts. End both fresh contexts and the conventional
   processes.
2. Enable the Go TLS lab with hybrid exchange required on the edge and
   backhaul. Advertise H3 for 60 seconds. Require verified HTTP/3 for the
   launcher HTML and catalog under each role, with a bounded maximum of
   twelve launcher navigations. No application request is replayed by
   the harness. Only read-only navigations may repeat.
3. Preserve both authenticated browser contexts and the server's synthetic
   state. Stop the advertising listener and start the TCP-only Go lab
   with the same authority, provider and identity. Check the UDP port is
   free. Require H2 for both documents and catalogs without any new login
   or advertisement. Verify both sign-outs and subsequent catalog denials.
   This exercises an unavailable UDP service. It cannot simulate a routed
   network silently dropping UDP packets.

Check browser-reported protocol, TLS information, response status and
Alt-Svc. Capture only the synthetic app list for visual inspection.
Discard usernames, credentials, cookies, URLs, log content and private
keys. The only durable evidence is the bounded observation and its
provenance. This adds no timing gate, mobile claim, release authorization
or change to the default listener.
