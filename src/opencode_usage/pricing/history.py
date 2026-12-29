"""Operation journal. Undo checks only the touched records, never rewinds other usage."""
from contextlib import closing, ExitStack
from datetime import datetime, timezone
import json
from uuid import uuid4

from .. import core, safety


def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS price_locks(
        message_id TEXT PRIMARY KEY, spec TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS price_history(
        id TEXT PRIMARY KEY, stamp TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL,
        count INTEGER NOT NULL, details TEXT NOT NULL, undone INTEGER DEFAULT 0)''')
    db.execute('''CREATE TABLE IF NOT EXISTS price_changes(
        operation TEXT, message_id TEXT, usage_hash TEXT, before_value TEXT, after_value TEXT,
        PRIMARY KEY(operation,message_id))''')


def exists(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def record(db, kind, label, count, details, operation=None):
    schema(db)
    key = operation or uuid4().hex
    db.execute('INSERT INTO price_history VALUES(?,?,?,?,?,?,0)',
               (key, datetime.now(timezone.utc).isoformat(), kind, label, count,
                json.dumps(details, ensure_ascii=False, allow_nan=False)))
    return key


def log(home, kind, label, count, details):
    ledger = home/'ledger.db'
    if not ledger.is_file() or ledger.is_symlink():
        return
    with closing(core.connect(ledger)) as db, db:
        return record(db, kind, label, count, details)


def listing(home, offset=0):
    if type(offset) is not int or offset < 0:
        raise ValueError('历史记录页码无效')
    with closing(core.readonly(home/'ledger.db')) as db:
        if not exists(db, 'price_history'):
            return []
        items = []
        for key, stamp, kind, label, count, details, undone in db.execute(
                'SELECT * FROM price_history ORDER BY stamp DESC LIMIT 50 OFFSET ?', (offset,)):
            info = json.loads(details)
            items.append(dict(id=key, stamp=stamp, kind=kind, label=label, count=count,
                              details=info, undoable=not undone and kind in ('rules', 'messages'), undone=bool(undone)))
        return items


def put(db, mid, value):
    cost, source, stamp, spec = value
    if cost is None:
        db.execute('DELETE FROM reference_costs WHERE message_id=?', (mid,))
    else:
        db.execute('INSERT OR REPLACE INTO reference_costs VALUES(?,?,?,?)', (mid, cost, source, stamp))
    if spec:
        db.execute('INSERT OR REPLACE INTO price_locks VALUES(?,?)', (mid, spec))
    else:
        db.execute('DELETE FROM price_locks WHERE message_id=?', (mid,))


def undo(home, key):
    if not isinstance(key, str) or not (home/'ledger.db').is_file():
        raise ValueError('请选择有效操作')
    with ExitStack() as files, closing(core.connect(home/'ledger.db')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        event = db.execute('SELECT kind,label,count,details FROM price_history WHERE id=? AND undone=0', (key,)).fetchone()
        if not event or event[0] not in ('messages', 'rules'):
            raise ValueError('操作不存在或已撤销')
        kind, label, count, details = event
        if kind == 'rules':
            from .rules import revert
            files.enter_context(revert(home, json.loads(details)))
        else:
            fields = ','.join('u.'+k for k in core.FIELDS)
            query = f'''SELECT {fields},c.cost_cny,c.source,c.calculated_at,l.spec,
                               h.usage_hash,h.before_value,h.after_value FROM price_changes h
                        JOIN usage u ON h.message_id=u.message_id
                        LEFT JOIN reference_costs c ON c.message_id=u.message_id
                        LEFT JOIN price_locks l ON l.message_id=u.message_id WHERE h.operation=?'''
            changes = []
            for row in db.execute(query, (key,)):
                if (core.content_hash(dict(values=row[:-7])) != row[-3]
                        or list(row[-7:-3]) != json.loads(row[-1])):
                    raise ValueError('相关消息已更新，请先处理后续操作。')
                changes.append((row[0], json.loads(row[-2])))
            if len(changes) != count:
                raise ValueError('历史明细不完整，已停止撤销。')
            safety.backup(home, 'before-undo')
            for mid, value in changes:
                put(db, mid, value)
        db.execute('UPDATE price_history SET undone=1 WHERE id=?', (key,))
        record(db, 'undo', '撤销 · ' + label, count, {'operation': key})
