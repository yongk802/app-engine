"""Export a periodic lab receipt without repeating the certificate hostname."""
import argparse
import hashlib
import json
from pathlib import Path


def encode(record):
    return (json.dumps(record, sort_keys=True, indent=2, allow_nan=False)+"\n").encode()


def identity(certificate):
    result = dict(certificate)
    if "hostname" in result:
        name = result.pop("hostname")
        if not isinstance(name, str) or not name or "hostname_sha256" in result:
            raise ValueError("invalid certificate name")
        result["hostname_sha256"] = hashlib.sha256(name.encode()).hexdigest()
    if result.keys() != {"hostname_sha256", "leaf", "trust"}:
        raise ValueError("invalid certificate fields")
    return result


def export(raw):
    record = json.loads(raw)
    name = record["certificate"].get("hostname")
    if not name or "source_run_sha256" in record or raw != encode(record):
        raise ValueError("expected an original canonical guest receipt")
    record["certificate"] = identity(record["certificate"])
    record["source_run_sha256"] = hashlib.sha256(raw).hexdigest()
    data = encode(record)
    if name.encode().lower() in data.lower():
        raise ValueError("name remains in exported record")
    return data


def verified(record, reference):
    """Verify the original bytes using the already-pinned certificate in memory."""
    if "source_run_sha256" not in record:
        return record["certificate"] == reference
    if record["certificate"] != identity(reference):
        return False
    original = dict(record, certificate=reference)
    expected = original.pop("source_run_sha256")
    return hashlib.sha256(encode(original)).hexdigest() == expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    data = export(args.source.read_bytes())
    with args.destination.open("xb") as stream:
        stream.write(data)
