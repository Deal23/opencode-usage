"""Bounded gzip transport for a standalone SQLite backup image, never a live DB."""
from contextlib import nullcontext
import gzip
import hashlib
import os
import zlib


_MIB = 1024 * 1024
_CHUNK = 64 * 1024


def limit_bytes():
    value = os.environ.get('OCU_MAX_BACKUP_MIB', '8192').strip()
    try:
        mib = int(value)
        if not value.isascii() or not value.isdecimal() or mib <= 0:
            raise ValueError
        return mib * _MIB
    except ValueError:
        raise ValueError('OCU_MAX_BACKUP_MIB 必须是正整数（MiB），或使用未压缩的 .db 备份。') from None


def check_size(size, limit):
    if size > limit:
        raise ValueError(f'gzip 备份未压缩大小超过 {limit // _MIB} MiB（OCU_MAX_BACKUP_MIB）')


def _transfer(source, target, declared, limit, digest=None):
    """Read to EOF (including the gzip trailer), but never write beyond either bound."""
    check_size(declared, limit)
    size = 0
    while True:
        chunk = source.read(min(_CHUNK, declared - size + 1))
        if not chunk:
            break
        size += len(chunk)
        check_size(size, limit)
        if size > declared:
            raise ValueError('gzip 备份的实际未压缩字节数与声明不一致')
        if target is not None:
            target.write(chunk)
        if digest is not None:
            digest.update(chunk)
    if size != declared:
        raise ValueError('gzip 备份的实际未压缩字节数与声明不一致')


def compress(image, archive, size, limit):
    with image.open('rb') as source, archive.open('wb') as raw:
        with gzip.GzipFile(filename='', fileobj=raw, mode='wb', compresslevel=6, mtime=0) as target:
            _transfer(source, target, size, limit)
        raw.flush()
        os.fsync(raw.fileno())


def expand(archive, size, limit, image=None):
    """Hash all expanded bytes, optionally saving them to a caller-owned private file."""
    digest = hashlib.sha256()
    try:
        with gzip.open(archive, 'rb') as source, (image.open('wb') if image else nullcontext()) as target:
            _transfer(source, target, size, limit, digest)
    except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
        raise ValueError('gzip 备份损坏或不完整') from exc
    return digest.hexdigest()
