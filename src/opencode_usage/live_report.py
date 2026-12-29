"""Compact interactive bootstrap plus version-bound message detail pages."""
import json
import secrets
import threading

from .files import file_stamp


def _data_span(raw):
    """Locate just the single-line JSON, preserving LF or CRLF in the surrounding script."""
    prefix = b'\nlet DATA = '
    offset = raw.find(prefix)
    if offset == -1:
        return None
    start = offset + len(prefix)
    newline = raw.find(b'\n', start)
    if newline == -1 or not raw.startswith(b'const ORIGINAL = DATA;', newline + 1):
        return None
    end = newline - (2 if raw[newline - 1:newline] == b'\r' else 1)
    if end <= start or raw[end:end + 1] != b';':
        return None
    return start, end


class LiveReport:
    threshold = 4 * 1024 * 1024

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.stamp = self.version = self.html = None
        self.rows = []

    def read(self):
        with self.lock:
            stamp = file_stamp(self.path)
            if stamp and self.stamp == stamp:
                return self.html
            raw = self.path.read_bytes()
            self.version = self.html = self.stamp = None
            self.rows = []
            if len(raw) < self.threshold or b'// OCU compact view' not in raw:
                return raw
            span = _data_span(raw)
            if span is None:
                return raw
            start, end = span
            try:
                small, details, version = self._compact(raw[start:end])
            except (ValueError, KeyError, TypeError, OverflowError):
                # An older or edited report may still be usable as standalone HTML.
                return raw
            self.html = b''.join((raw[:start], small, raw[end:]))
            self.rows, self.version, self.stamp = details, version, stamp
            return self.html

    @staticmethod
    def _compact(body):
        data = json.loads(body)
        if not isinstance(data, dict) or not isinstance(data.get('rows'), list):
            raise ValueError('报告缺少消息列表')
        names, groups, points, details = {}, [], [], []
        sources = {}
        for r in data.pop('rows'):
            key = (r['sid'], r['prov'], r['model'], r['title'], r['proj'], r['devices'], tuple(r['device_ids']))
            if key not in names:
                names[key] = len(groups)
                groups.append(key)
            source = r.get('price_source', '')
            source_index = sources.setdefault(source, len(sources))
            points.append([names[key], r['t'], r['message_id'], r['in'], r['out'], r['reason'], r['cr'], r['cw'],
                           r['cost'], r['original_cost'], int(r['cost_missing']), r.get('saving'), r.get('lock'),
                           source_index])
            details.append((r['message_id'], source, r.get('locked_rate')))
        version = secrets.token_hex(12)
        data.update(paged=version, groups=groups, points=points, price_sources=list(sources))
        small = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).replace('<', '\\u003c')
        return small.encode('utf-8'), details, version

    def page(self, request):
        with self.lock:
            if not self.version or request.get('version') != self.version or file_stamp(self.path) != self.stamp:
                raise ValueError('报告已更新，请刷新页面后再查看明细。')
            ids = request.get('indices')
            if (not isinstance(ids, list) or len(ids) > 100
                    or any(type(i) is not int or not 0 <= i < len(self.rows) for i in ids)):
                raise ValueError('明细页无效')
            return [dict(zip(('message_id', 'price_source', 'locked_rate'), self.rows[i])) for i in ids]
