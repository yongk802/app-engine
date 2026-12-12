"""Independent operator trust roots for publisher and builder attestations.

No key, repository or builder is learned from the store. These signatures
authenticate claims by selected identities; they do not prove code is benign
or that a build is reproducible, and never replace execution approval.

Keys may be Ed25519 or ML-DSA (FIPS 204). ``signature_policy`` decides whether
a classical Ed25519 signature alone is enough, or whether post-quantum ML-DSA
signatures are also (``hybrid``) or instead (``post-quantum``) required.
"""
from __future__ import annotations

import base64
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import stat

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import mldsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .store_contracts import Release, StoreError


SIGNATURE_POLICIES = ('classical', 'hybrid', 'post-quantum')
_KEY_TYPES = {
    'ed25519': Ed25519PublicKey.from_public_bytes,
    'ml-dsa-65': mldsa.MLDSA65PublicKey.from_public_bytes,
    'ml-dsa-87': mldsa.MLDSA87PublicKey.from_public_bytes,
}
_MAX_SIGNATURES = 4


def load_public_key(value: object) -> tuple[str, bytes, object]:
    """A policy key: a base64 Ed25519 key, or ``{"alg", "public_key"}``."""
    if isinstance(value, str):
        algorithm, encoded = 'ed25519', value
    elif isinstance(value, dict) and set(value) == {'alg', 'public_key'} and value['alg'] in _KEY_TYPES:
        algorithm, encoded = value['alg'], value['public_key']
    else:
        raise ValueError('unsupported key')
    if not isinstance(encoded, str):
        raise ValueError('unsupported key')
    raw = base64.b64decode(encoded, validate=True)
    try:
        return algorithm, raw, _KEY_TYPES[algorithm](raw)
    except UnsupportedAlgorithm as exc:
        raise ValueError(f'{algorithm} is not supported by this cryptography backend') from exc


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def release_statement(release: Release, publisher: str, key_id: str, provenance: dict) -> dict:
    metadata = asdict(release)
    metadata.pop('attestation')
    return {'type': 'app-engine-release-v1', 'release': metadata,
            'publisher': publisher, 'key_id': key_id, 'provenance': provenance}


class PublisherPolicy:
    def __init__(self, raw: dict | None = None):
        raw = raw if raw is not None else {'mode': 'allow_unsigned', 'publishers': {}, 'builders': {}}
        try:
            if (not {'mode', 'publishers', 'builders'} <= set(raw) <= {'mode', 'publishers', 'builders', 'signature_policy'}
                    or raw['mode'] not in {'require_signed', 'allow_unsigned'}
                    or raw.get('signature_policy', 'classical') not in SIGNATURE_POLICIES):
                raise ValueError()
            for kind in ('publishers', 'builders'):
                group = raw[kind]
                if not isinstance(group, dict) or len(group) > 128:
                    raise ValueError()
                for name, identity in group.items():
                    required = {'keys', 'revoked_keys', 'apps', 'repository'}
                    if kind == 'publishers':
                        required.add('builders')
                    if (not isinstance(name, str) or not name or len(name) > 200
                            or not isinstance(identity, dict) or set(identity) != required
                            or not isinstance(identity['keys'], dict) or not 1 <= len(identity['keys']) <= 16
                            or not isinstance(identity['repository'], str) or not identity['repository'].startswith('https://')):
                        raise ValueError()
                    for key_id, key in identity['keys'].items():
                        if not isinstance(key_id, str) or not key_id or len(key_id) > 100:
                            raise ValueError()
                        load_public_key(key)
                    for field in ('apps', 'revoked_keys', *(('builders',) if kind == 'publishers' else ())):
                        if (not isinstance(identity[field], list) or len(identity[field]) > 128
                                or any(not isinstance(item, str) or not item or len(item) > 200 for item in identity[field])):
                            raise ValueError()
            for publisher in raw['publishers'].values():
                publisher_keys = {load_public_key(key)[1] for key in publisher['keys'].values()}
                for builder_name in publisher['builders']:
                    builder = raw['builders'][builder_name]
                    builder_keys = {load_public_key(key)[1] for key in builder['keys'].values()}
                    if publisher_keys & builder_keys:
                        raise ValueError('publisher and builder keys must be separate')
            # Snapshot caller-owned data, so changing a parsed store cannot mutate policy.
            self.raw = json.loads(json.dumps(raw))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise StoreError('invalid_publisher_policy', 'Publisher trust policy is invalid.') from exc

    @classmethod
    def from_file(cls, path: Path) -> PublisherPolicy:
        status = path.lstat()
        if (not stat.S_ISREG(status.st_mode) or status.st_size > 65536
                or (os.name != 'nt' and (status.st_uid not in {0, os.getuid()} or status.st_mode & 0o022))):
            raise StoreError('invalid_publisher_policy', 'Publisher policy must be an operator-controlled regular file.')
        if os.name != 'nt':
            # File mode alone is insufficient if an app can replace its parent.
            for parent in path.resolve(strict=True).parents:
                info = parent.stat()
                root_sticky = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
                if info.st_uid not in {0, os.getuid()} or (info.st_mode & 0o022 and not root_sticky):
                    raise StoreError('invalid_publisher_policy', 'Publisher policy ancestors must be operator controlled.')
        try:
            raw = json.loads(path.read_bytes())
            if not isinstance(raw, dict):
                raise ValueError('policy must be an object')
            return cls(raw)
        except (ValueError, UnicodeError) as exc:
            raise StoreError('invalid_publisher_policy', 'Publisher trust policy is invalid.') from exc

    @property
    def signature_policy(self) -> str:
        return self.raw.get('signature_policy', 'classical')

    def _verify(self, kind: str, name: str, signer: dict, statement: dict,
                app_id: str, repository: str) -> list[str]:
        """Verify every signature by one identity and return their algorithms.

        ``signer`` is the envelope (or provenance) object: its primary
        ``key_id``/``signature`` plus optional extra ``signatures``. Each must be
        made by a distinct, current key of this identity, and all must verify.
        """
        identity = self.raw[kind][name]
        if app_id not in identity['apps'] or repository != identity['repository']:
            raise ValueError('untrusted identity or scope')
        extra = signer.get('signatures', [])
        if not isinstance(extra, list) or not extra and 'signatures' in signer:
            raise ValueError('signatures must be a non-empty list')
        pairs = [{'key_id': signer['key_id'], 'signature': signer['signature']}, *extra]
        if len(pairs) > _MAX_SIGNATURES:
            raise ValueError('too many signatures')
        message = canonical(statement)
        seen: set[str] = set()
        algorithms: list[str] = []
        for pair in pairs:
            if not isinstance(pair, dict) or set(pair) != {'key_id', 'signature'}:
                raise ValueError('malformed signature')
            key_id, signature = pair['key_id'], pair['signature']
            if not isinstance(key_id, str) or not isinstance(signature, str) or key_id in seen:
                raise ValueError('malformed or repeated signature')
            seen.add(key_id)
            if key_id in identity['revoked_keys']:
                raise ValueError('revoked key')
            algorithm, _, public = load_public_key(identity['keys'][key_id])
            public.verify(base64.b64decode(signature, validate=True), message)
            algorithms.append(algorithm)
        classical = 'ed25519' in algorithms
        post_quantum = any(algorithm.startswith('ml-dsa') for algorithm in algorithms)
        if self.signature_policy == 'hybrid' and not (classical and post_quantum):
            raise ValueError('hybrid policy needs Ed25519 and ML-DSA signatures')
        if self.signature_policy == 'post-quantum' and not post_quantum:
            raise ValueError('post-quantum policy needs an ML-DSA signature')
        return sorted(set(algorithms))

    def verify(self, release: Release) -> None:
        if not release.attestation:
            if self.raw['mode'] == 'require_signed':
                raise StoreError('publisher_verification_failed', 'A trusted publisher and builder signature are required.')
            return
        try:
            envelope = json.loads(release.attestation)
            base = {'publisher', 'key_id', 'signature', 'provenance'}
            if not isinstance(envelope, dict) or not base <= set(envelope) <= base | {'signatures'}:
                raise ValueError()
            provenance = envelope['provenance']
            base = {'statement', 'key_id', 'signature'}
            if not isinstance(provenance, dict) or not base <= set(provenance) <= base | {'signatures'}:
                raise ValueError()
            statement = provenance['statement']
            if (not isinstance(statement, dict)
                    or set(statement) != {'type', 'app_id', 'version', 'sha256', 'size_bytes', 'builder', 'repository', 'commit'}
                    or statement['type'] != 'app-engine-provenance-v1'
                    or statement['app_id'] != release.id or statement['version'] != release.version
                    or statement['sha256'] != release.sha256 or type(statement['size_bytes']) is not int
                    or statement['size_bytes'] != release.size_bytes
                    or not isinstance(statement['commit'], str) or not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', statement['commit'])):
                raise ValueError()
            publisher, key_id = envelope['publisher'], envelope['key_id']
            builder, repository = statement['builder'], statement['repository']
            if builder not in self.raw['publishers'][publisher]['builders']:
                raise ValueError()
            self._verify('builders', builder, provenance, statement, release.id, repository)
            self._verify('publishers', publisher, envelope,
                         release_statement(release, publisher, key_id, provenance), release.id, repository)
        except (ValueError, TypeError, KeyError, AttributeError, InvalidSignature) as exc:
            raise StoreError('publisher_verification_failed', 'Publisher or build provenance verification failed.') from exc
