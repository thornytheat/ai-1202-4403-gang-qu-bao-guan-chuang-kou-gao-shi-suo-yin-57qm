#!/usr/bin/env python3
"""词典更正撤回端到端演示（标准库 + 仓库内 quaybulletin 包）。

用法：
    PYTHONPATH=src python3 scripts/demo_withdrawal.py
    PYTHONPATH=src python3 scripts/demo_withdrawal.py --db /tmp/withdraw-demo.sqlite3

场景：第 2 版词典把“夜班报关”错指到 south beta 指引席；第 3 版另签
“夜班报关专窗 -> east gamma 另签台”，与错指叫法共用“夜班报关”一段。
撤回单要求系统核对两个登记接办柜台并裁定最小范围，然后重试同一单。
"""
import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from quaybulletin.desk import NoticeDesk  # noqa: E402
from quaybulletin.fixtures import load_settings  # noqa: E402

T0 = 1780000000
CHECK_AT = 1780001100

CATALOG = [
    {'operation': 'upsert', 'sequence': 1, 'identifier': 'desk-north',
     'title': 'north alpha 接办柜', 'detail': '登记册指定的接办柜台，凭回执受理。',
     'source': '登记点1', 'district': '北区', 'category': '单证类别甲', 'partner': 'p',
     'tags': ['north alpha', '港区登记'], 'audience': ['public'],
     'opens': T0, 'closes': 2051193600, 'capacity': 5, 'desk_grade': 3.0,
     'fallback': 24, 'quality': 0.9, 'flags': []},
    {'operation': 'upsert', 'sequence': 1, 'identifier': 'desk-south',
     'title': 'south beta 指引席', 'detail': '被错误更正指向的散货席位。',
     'source': '登记点2', 'district': '中区', 'category': '单证类别乙', 'partner': 'p',
     'tags': ['south beta', '港区登记'], 'audience': ['public'],
     'opens': T0, 'closes': 2051193600, 'capacity': 5, 'desk_grade': 3.0,
     'fallback': 24, 'quality': 0.9, 'flags': []},
    {'operation': 'upsert', 'sequence': 1, 'identifier': 'desk-east',
     'title': 'east gamma 另签台', 'detail': '后签叫法独立指向的接办席。',
     'source': '登记点3', 'district': '东区', 'category': '单证类别甲', 'partner': 'p',
     'tags': ['east gamma', '港区登记'], 'audience': ['public'],
     'opens': T0, 'closes': 2051193600, 'capacity': 5, 'desk_grade': 3.0,
     'fallback': 24, 'quality': 0.9, 'flags': []},
]

ORDER = {
    'order_id': 'withdraw-demo-001',
    'expected_generation': 3,
    'effective_at': 1780001000,
    'correction_generation': 2,
    'reason': '夜班报关被错指到 south beta',
    'checks': [
        {'text': '夜班报关', 'registered_desk': 'desk-north', 'at': CHECK_AT},
        {'text': '夜班报关专窗', 'registered_desk': 'desk-east', 'at': CHECK_AT},
    ],
}


def main():
    parser = argparse.ArgumentParser(description='词典更正撤回演示')
    parser.add_argument('--db', type=Path, default=None)
    args = parser.parse_args()
    temporary = None
    if args.db is None:
        temporary = TemporaryDirectory(prefix='quay-withdraw-')
        db_path = Path(temporary.name) / 'withdraw.sqlite3'
    else:
        db_path = args.db
    desk = NoticeDesk(db_path, load_settings(), clock=lambda: 1780002000)

    desk.manage('stage', {'draft': 'reg', 'expected_generation': 0, 'changes': CATALOG})
    desk.manage('publish', {'draft': 'reg', 'effective_at': T0})
    desk.manage('lexicon', {'expected_generation': 0, 'effective_at': T0,
                            'entries': [{'source': '夜班报关', 'target': 'north alpha', 'priority': 20}]})
    desk.manage('restrictions', {'expected_generation': 0, 'effective_at': T0, 'rules': []})
    desk.manage('lexicon', {'expected_generation': 1, 'effective_at': 1780000600,
                            'entries': [{'source': '夜班报关', 'target': 'south beta', 'priority': 40}]})
    desk.manage('lexicon', {'expected_generation': 2, 'effective_at': 1780000800, 'entries': [
        {'source': '夜班报关', 'target': 'south beta', 'priority': 40},
        {'source': '夜班报关专窗', 'target': 'east gamma', 'priority': 30}]})

    def ask(text, request_id, at):
        result = desk.search({'request_id': request_id, 'subject': 'demo', 'text': text, 'at': at,
                             'amount': 1, 'desk_grade': 3.0, 'limit': 4}, 'reader')
        return {'text': text, 'top': result['customs_desks'][0]['identifier'] if result['customs_desks'] else None,
                'rewrite': result['query']['replacements']}

    before = {'bad_phrase': ask('夜班报关', 'demo-before-bad', 1780000700),
              'late_phrase_under_bad': ask('夜班报关专窗', 'demo-before-late', 1780000900)}
    report = desk.manage('withdraw', ORDER)
    retry = desk.manage('withdraw', dict(ORDER))
    after = {'corrected_phrase': ask('夜班报关', 'demo-after-a', CHECK_AT),
             'later_alias': ask('夜班报关专窗', 'demo-after-b', CHECK_AT)}
    archive = desk.receipt_archive('reader', 'demo-after-a')

    output = {
        'before_withdrawal': before,
        'withdrawal': {'order_id': report['order_id'], 'mode': report['scope']['mode'],
                       'lexicon_generation': report['lexicon']['generation'],
                       'removed': report['scope']['removed_rules'],
                       'added': report['scope']['added_rules'],
                       'checks': [{'text': c['text'], 'registered': c['registered_desk'],
                                   'actual_top': c['actual_top'], 'conforms': c['conforms']}
                                  for c in report['checks']],
                       'candidate_modes': [{'mode': c['mode'], 'conforms': c['conforms']}
                                          for c in report['candidates']]},
        'retry': {'duplicate': retry['duplicate'], 'lexicon_generation': retry['lexicon']['generation']},
        'after_withdrawal': after,
        'archive_receipt': {'request_id': 'demo-after-a',
                            'terms_used': archive['query']['replacements'],
                            'counter_used': archive['customs_desks'][0]['identifier']},
    }
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    if temporary is not None:
        temporary.cleanup()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
