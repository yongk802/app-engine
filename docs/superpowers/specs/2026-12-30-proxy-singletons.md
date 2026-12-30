# Standalone response metadata on managed routes

A managed GET crosses two Uvicorn servers. The standalone server emits
Date and Server itself even when the private child supplies both. During
Q-O01 on macOS the nginx rollback reported duplicate upstream response
fields in six warnings over three managed GETs. The log guard detected
the synthetic session path. Treat that attempt as a failure.

Let the standalone router explicitly delegate Date and Server to its
host. Drop all copies of those two private fields, including mixed case,
only on managed HTTP responses for hosts selecting that behavior. Preserve
the shared router default, gateway DTOs, response status, streaming,
repeated application headers, cache controls, security defaults and cookies.
No nginx logging, timeout or diagnostic filtering changes. No new listener.

Check both router modes offline. On a staged launch, require a single
wire Date and at most one Server for managed health, verified fallback,
clean nginx diagnostics and the original release deadlines. Test current
default, advertised and restored paths. Revert the host opt-in to back
out, retaining the failed evidence and blocking release if duplicates
recur. No change to any other host or running service.
