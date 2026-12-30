"""One explicitly registered Go 1.27.5 pressure build, separate from the original series."""

REVISION = "9589f65c40949a3ed2d305f96f1dba2dc4c067bd"
RECEIPT_SHA256 = "a38a8864c6acbca8ecc598806cfbe7a572697f73c795e2ca87cf487408364098"
COMPILER = "go version go1.27.5 darwin/arm64"
EDGE = "4d6302363a4c1a631999e2d9a48c72a7b9f7cd4a92f8265f6a55332739fb5380"
CLIENT = "9194aa734443a224cda83d4fb3b2b7c35b7763a64a7c17339eb6d4aecc7491eb"


def matches(run, metadata):
    declared = run["environment"]["declared_vm"]
    common = {
        "version": "go1.27.5", "vcs": "git", "vcs.revision": REVISION, "vcs.modified": "false",
        "GOARCH": "arm64", "GOOS": "linux", "CGO_ENABLED": "0",
    }
    return (
        declared.get("LAB_REVISION") == REVISION and declared.get("LAB_GO_VERSION") == COMPILER
        and run.get("edge_sha256") == EDGE and run.get("client_sha256") == CLIENT
        and metadata == {"edge": dict(common, sha256=EDGE), "resource-client": dict(common, sha256=CLIENT)}
    )
