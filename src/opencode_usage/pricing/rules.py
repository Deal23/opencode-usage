"""Versioned file edits, reversible imports and portable price tables."""
import csv
from contextlib import contextmanager
import io
import json
from uuid import uuid4

from .. import core, reporting
from ..workspace import active_price_path
from . import history


def key(rule):
    return tuple(rule[k] for k in ('provider', 'model', 'effective_from'))


@contextmanager
def published(home, path, original, rules):
    """Keep the previous file until the journal transaction commits."""
    from ..prices import _local_bytes, _validate_rules
    _validate_rules(rules)
    base = reporting.settings(home)
    reporting.validate(dict(base, prices=[*base['prices'], *rules]))
    folder = home/'backups'
    if folder.is_symlink():
        raise ValueError('价格备份目录不能是符号链接。')
    if original is not None:
        core.atomic_bytes(folder/f'model-prices-before-edit-{uuid4().hex}.json', original)
    if active_price_path(home) != path or _local_bytes(path) != original:
        raise ValueError('价格文件已变化，请重新预览。')
    core.atomic_json(path, rules)
    try:
        yield
    except Exception as exc:
        expected = json.dumps(rules, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
        if _local_bytes(path) != expected:
            raise ValueError('历史写入失败，价格文件已被其他程序修改，请核对备份。') from exc
        if original is None:
            path.unlink()
        else:
            core.atomic_bytes(path, original)
        raise


def save_changes(home, path, original, rules, changes, label):
    with published(home, path, original, rules):
        history.log(home, 'rules', label, len(changes), dict(path=str(path.resolve()), changes=changes))


def revert(home, details):
    from ..prices import price_file
    path, original, rules, _ = price_file(home)
    if str(path.resolve()) != details['path']:
        raise ValueError('请先切换回原价格文件。')
    for item in details['changes']:
        if item['after'] is None:
            if any(key(r) == key(item['before']) for r in rules):
                raise ValueError('同日期价格已重新创建，请先处理后续修改。')
            rules.insert(item['position'], item['before'])
            continue
        if item['after'] not in rules:
            raise ValueError('相关价格已修改，请先撤销后续修改。')
        i = rules.index(item['after'])
        if item['before'] is None:
            del rules[i]
        else:
            rules[i] = item['before']
    return published(home, path, original, rules)


COLUMNS = ('provider','model','effective_from','currency',*core.COUNTS,'source','multiplier','fixed_fx')


def export_csv(rules):
    text = io.StringIO(newline='')
    out = csv.writer(text)
    out.writerow((*COLUMNS, 'extra_json'))
    for rule in rules:
        def cell(value):
            if isinstance(value, str) and value.startswith(('=', '+', '-', '@', "'", '\t','\r')):
                return "'" + value
            return value
        out.writerow([cell(rule.get(k)) for k in COLUMNS] + [
            json.dumps({k:v for k,v in rule.items() if k not in COLUMNS}, ensure_ascii=False)])
    return text.getvalue()


def parse(text):
    if not isinstance(text, str):
        raise ValueError('请提供 JSON 数组或 CSV 文件。')
    text = text.lstrip('\ufeff \n\r\t')
    if text.startswith('['):
        return json.loads(text)
    rows = []
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or set(reader.fieldnames) - {*COLUMNS, 'extra_json'}:
        raise ValueError('CSV 表头无效，请先导出模板。')
    for values in reader:
        extra = json.loads(values.pop('extra_json', '') or '{}')
        if not isinstance(extra, dict) or set(extra).intersection(COLUMNS) or None in values:
            raise ValueError('CSV 附加字段无效')
        for k, v in values.items():
            if v:
                extra[k] = float(v) if k in (*core.COUNTS,'multiplier','fixed_fx') else v.removeprefix("'")
        rows.append(extra)
    return rows


def batch(home, data, save):
    from ..prices import _validate_rules, price_file
    path, original, rules, version = price_file(home)
    if version != data.get('version'):
        raise ValueError('价格文件已变化，请重新加载。')
    _validate_rules(rules)
    remove = data.get('remove') is True
    if 'indices' in data:
        indices, factor = data['indices'], data.get('multiplier')
        if (not isinstance(indices, list) or not indices
                or any(type(i) is not int or not 0 <= i < len(rules) for i in indices)
                or len(indices)!=len(set(indices))
                or not remove and (not core.finite_number(factor) or not 0 <= factor <= 10000)):
            raise ValueError('批量选择或倍率无效')
        incoming = [rules[i] if remove else dict(rules[i], multiplier=factor) for i in sorted(indices)]
    elif remove:
        raise ValueError('请先勾选要删除的规则。')
    else:
        incoming = parse(data.get('text'))
    _validate_rules(incoming)
    if not incoming or any(not all(s.strip() for s in key(r)) or not any(r.get(k) is not None for k in core.COUNTS) for r in incoming):
        raise ValueError('请提供完整的规则和单价。')
    current = {key(r):r for r in rules}
    if remove:
        changes = [dict(before=rules[i], after=None, position=i) for i in sorted(indices)]
    else:
        changes = [dict(before=current.get(key(r)), after=r) for r in incoming if current.get(key(r)) != r]
    if not changes:
        raise ValueError('没有需要更新的价格。')
    conflicts = [c for c in changes if c['before']]
    digest = core.content_hash(dict(version=version, changes=changes))
    if not save:
        return dict(digest=digest, count=len(changes), conflicts=conflicts, changes=changes)
    if (not data.get('digest') == digest or data.get('confirm') is not True
            or (conflicts and data.get('overwrite') is not True)):
        raise ValueError('请核对冲突并重新确认。')
    if remove:
        for r in incoming:
            del current[key(r)]
    else:
        current.update((key(r),r) for r in incoming)
    save_changes(home, path, original, list(current.values()), changes, '删除规则' if remove else '批量调整 / 导入')
    return {'message':f"已{'删除' if remove else '保存'} {len(changes)} 条规则；请按需补算或重算历史。"}
