"""Read exactly the compressed bytes covered by a snapshot manifest."""

import gzip
import hashlib
import tempfile


def verified_lines(path, declaration):
    """Verify before parsing, without reopening a possibly replaced source."""
    digest = hashlib.sha256()
    with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as checked:
        with path.open('rb') as source:
            while block := source.read(1024 * 1024):
                digest.update(block)
                checked.write(block)
        if digest.hexdigest() != declaration.get('sha256'):
            raise ValueError(f'{path.name}: checksum mismatch')
        checked.seek(0)
        count = 0
        with gzip.open(checked, 'rt', encoding='utf-8') as stream:
            for count, line in enumerate(stream, 1):
                yield count, line
        if count != declaration['records']:
            raise ValueError(f"{path.name}: record count mismatch ({count} != {declaration['records']})")
