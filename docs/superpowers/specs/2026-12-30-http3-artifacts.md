# Standalone lab release artifacts

Predeclared December 30, 2026 for Q-L01, Q-S10 and Q-O01. This covers the
macOS ARM64 lab installation. Cross-compilation can only establish that
an artifact builds. No release, signing, network download or system install.

* Use an unprivileged clean standalone checkout and a new private directory
  outside the working tree. Archive the explicit operator input list from
  HEAD, reject links, and verify exact hashes before and after the trial.
* Use offline cached CPython 3.15.2, pinned setuptools 84.2.1 and wheel
  0.48.0. Build the same wheel twice with a fixed ZIP epoch. Require identical
  hashes. Install the locked runtime with offline uv sync, the exact wheel
  with no new dependencies, check the dependency graph, installed RECORD
  entries, top-level files and location of the actual package entry points.
  Record tool versions. This check uses the lock and local cache. It does
  not authenticate an external publisher or replace a dependency audit.
* Verify the Go module lock. Build the edge with Go 1.27.2, CGO off,
  offline module verification and no workspace substitution. Validate
  target, revision and clean metadata per artifact. Preserve checksums
  separately for host client libraries and the operator archive.
* Run the installed app-engine command and isolated Python module from
  outside the source tree, on disposable state, without user credentials.
  Require launcher and application integrity, default verified conventional
  behavior on loopback, and opt-in Go readiness with independent H1, H2
  and H3 verification, TLS 1.3 and strict hybrid enforcement. Confirm
  owned listener and process teardown within ten seconds. A startup,
  integrity or cleanup failure cannot be replaced by a successful build.
* Keep the conventional source install and native platform checks separate.
  No credit for absent native platforms, other interpreters, production
  identity, mobile, real external certificates or integration with Atrium.
