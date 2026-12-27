"""Fixed non-streaming producer for the networkless verifier, with no credit protocol."""
import os

SIZE = 3 << 20
WORKER_LIMIT = 64 << 20


def materialize():
    return bytes(range(256)) * (SIZE // 256)


def produce():
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (WORKER_LIMIT, WORKER_LIMIT))
    resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    resource.setrlimit(resource.RLIMIT_NOFILE, (8, 8))
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    # A single eager allocation and blocking write. Handle short writes
    # without creating a second copy of the unread suffix.
    remaining = memoryview(materialize())
    while remaining:
        written = os.write(1, remaining)
        if not written:
            raise RuntimeError("closed producer pipe")
        remaining = remaining[written:]


if __name__ == "__main__":
    produce()
