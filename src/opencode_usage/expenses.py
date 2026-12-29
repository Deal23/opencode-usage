"""Private cash transactions and monthly limits, independent of usage pricing."""
from datetime import date
import json
from uuid import uuid4

from . import core, workspace


KINDS = ('订阅', '按量付费', '充值', '赠送', '余额抵扣', '月预算')


def validate(row):
    if not isinstance(row, dict) or row.get('kind') not in KINDS:
        raise ValueError('支出类型无效')
    if any(not isinstance(row.get(k), str) or not row[k].strip() for k in ('provider','date')):
        raise ValueError('请填写供应商与日期。')
    amount = row.get('amount')
    if not core.finite_number(amount) or not 0 <= amount <= 1e12:
        raise ValueError('金额必须是有效的非负人民币金额。')
    day = date.fromisoformat(row['date'])
    end = row.get('end','')
    if not isinstance(end,str) or (end and date.fromisoformat(end) < day):
        raise ValueError('到期日不能早于开始日期。')
    note = row.get('note','')
    if not isinstance(note,str) or len(note)>500 or len(row['provider'])>200:
        raise ValueError('请缩短名称或备注。')
    return dict(provider=row['provider'].strip(), date=day.isoformat(), kind=row['kind'],
                amount=round(amount,2), end=end, note=note)


def manage(home, action, data):
    path = workspace.state_path(home, 'expenses.json')
    rows = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    if not isinstance(rows,list):
        raise ValueError('支出文件格式无效')
    for row in rows:
        validate(row)
        if not isinstance(row.get('id'),str):
            raise ValueError('支出记录缺少编号')
    if action != 'expenses-get':
        if data.get('version') != core.content_hash(dict(rows=rows)) or data.get('confirm') is not True:
            raise ValueError('请重新加载支出记录并确认。')
        key = data.get('id')
        if key:
            if not any(r['id']==key for r in rows):
                raise ValueError('支出记录已变化')
            rows = [r for r in rows if r['id'] != key]
        if action == 'expenses-save':
            row = validate(data.get('row'))
            if row['kind']=='月预算' and any(r['kind']=='月预算' and r['provider']==row['provider'] and r['date'][:7]==row['date'][:7] for r in rows):
                raise ValueError('该供应商当月已有预算，请编辑原记录。')
            rows.append(dict(row,id=key or uuid4().hex))
        elif action!='expenses-delete' or not key:
            raise ValueError('支出操作无效')
        core.atomic_json(path,rows)
    return dict(rows=rows,version=core.content_hash(dict(rows=rows)))
