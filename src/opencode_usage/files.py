"""Atomic generated files and bounded gzip snapshot transport."""
from contextlib import contextmanager
import gzip
import os
from pathlib import Path
import tempfile
import zlib


_MIB = 1024 * 1024


def file_stamp(path):
    """Identity and change indicators; ignore access time changed by our own reads."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def snapshot_file_info(path, stamp=None):
    """Report the published encoding and actual file length without reading its payload again.

    Pass a verified ``file_stamp`` tuple to avoid a second metadata lookup and to
    tie the reported size to the exact file version that was just validated.
    """
    path = Path(path).expanduser()
    size = stamp[3] if stamp is not None else path.stat().st_size
    return {'format': 'gzip' if path.suffix.lower() == '.gz' else 'json', 'bytes': size}


class GzipLimitError(ValueError):
    """A policy limit, not corruption that an exporter should repair."""


def _gzip_limit():
    value = os.environ.get('OCU_MAX_GZIP_MIB', '512').strip()
    try:
        mib = int(value)
        if not value.isascii() or not value.isdecimal() or mib <= 0:
            raise ValueError
    except ValueError:
        raise GzipLimitError('OCU_MAX_GZIP_MIB 必须是正整数（MiB）；请修正设置或使用未压缩的 .json 快照。') from None
    return mib * _MIB


def _check_size(path, size, limit):
    if size > limit:
        raise GzipLimitError(f'gzip 快照未压缩大小超过 {limit // _MIB} MiB：{path}；'
                             '请仅在可信设备上增大 OCU_MAX_GZIP_MIB，或使用未压缩的 .json 快照。')


def read_gzip_text(path):
    limit = _gzip_limit()
    data = bytearray()
    try:
        with gzip.open(path, 'rb') as stream:
            # Count actual expanded bytes across all members, not the trailer's ISIZE.
            while True:
                chunk = stream.read(min(64 * 1024, limit - len(data) + 1))
                if not chunk:
                    break
                _check_size(path, len(data) + len(chunk), limit)
                data.extend(chunk)
    except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
        raise ValueError(f'gzip 快照损坏或不完整: {path}') from exc
    return data.decode('utf-8')


def atomic_output(path, encoding='utf-8', newline=None):
    return _atomic_file(path, 'w', encoding=encoding, newline=newline)


@contextmanager
def atomic_gzip_output(path):
    limit = _gzip_limit()
    # Finalize the gzip trailer before flushing, fsyncing and replacing the file.
    with _atomic_file(path, 'wb') as raw, gzip.open(raw, 'wt', encoding='utf-8', compresslevel=6) as stream:
        yield stream
        stream.flush()
        # GzipFile.tell() counts uncompressed bytes, including multibyte UTF-8.
        _check_size(path, stream.buffer.tell(), limit)


@contextmanager
def _atomic_file(path, mode, **kwargs):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, mode, **kwargs) as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.replace(temporary, path)
        except PermissionError as exc:
            raise PermissionError(f'无法替换文件：{path}；请关闭占用它的 Excel 或其他程序，并检查目录写入权限后重试。原文件未替换。') from exc
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
