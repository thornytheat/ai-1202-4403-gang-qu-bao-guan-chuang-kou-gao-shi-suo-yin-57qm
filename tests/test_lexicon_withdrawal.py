"""词典更正撤回：范围裁定、幂等重试、后签叫法保留与历史回执追溯。

对应需求：
- 撤回让检索指错柜台的词典更正，生效后新查台纠正错指；
- 误改后另签且能独立指向正确柜台的叫法仍可用（含共用短语段）；
- 同一撤回单超时重试只生效一次；
- 词典规则更新后原回执仍可查到当时的叫法与柜台；
- 系统核对查台结果与登记接办柜台，裁定撤回范围。
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from quaybulletin.desk import NoticeDesk
from quaybulletin.fixtures import load_scenario, load_settings, stage_initial
from quaybulletin.lexicon_withdrawal.adjudication import (
    ProbeOutcome, ScopeCandidate, adjudicate,
)
from quaybulletin.lexicon_withdrawal.contracts import WithdrawalOrder
from quaybulletin.server import Service
from quaybulletin.storage import Problem

T0 = 1780000000
CHECK_AT = 1780001100
CLOCK_NOW = 1780002000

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

GOOD_RULE = {'source': '夜班报关', 'target': 'north alpha', 'priority': 20}
BAD_RULE = {'source': '夜班报关', 'target': 'south beta', 'priority': 40}
LATE_RULE = {'source': '夜班报关专窗', 'target': 'east gamma', 'priority': 30}


def shared_phrase_order(order_id='withdraw-001', expected_generation=3, effective_at=1780001000,
                        reason='夜班报关被错指到 south beta'):
    return {
        'order_id': order_id,
        'expected_generation': expected_generation,
        'effective_at': effective_at,
        'correction_generation': 2,
        'reason': reason,
        'checks': [
            {'text': '夜班报关', 'registered_desk': 'desk-north', 'at': CHECK_AT},
            {'text': '夜班报关专窗', 'registered_desk': 'desk-east', 'at': CHECK_AT},
        ],
    }


class WithdrawalScenario(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'withdraw.sqlite3'
        self.clock = CLOCK_NOW
        self.desk = NoticeDesk(self.db, load_settings(), lambda: self.clock)
        self.seed_shared_register()

    def seed_shared_register(self):
        self.desk.manage('stage', {'draft': 'reg', 'expected_generation': 0, 'changes': CATALOG})
        self.desk.manage('publish', {'draft': 'reg', 'effective_at': T0})
        # 第 1 版词典：原始正确叫法。
        self.desk.manage('lexicon', {'expected_generation': 0, 'effective_at': T0, 'entries': [GOOD_RULE]})
        self.desk.manage('restrictions', {'expected_generation': 0, 'effective_at': T0, 'rules': []})
        # 第 2 版：错误更正，把同一叫法指到错台。
        self.desk.manage('lexicon', {'expected_generation': 1, 'effective_at': 1780000600, 'entries': [BAD_RULE]})
        # 第 3 版：误改后另签的叫法，与误改叫法共用“夜班报关”一段。
        self.desk.manage('lexicon', {'expected_generation': 2, 'effective_at': 1780000800,
                                     'entries': [BAD_RULE, LATE_RULE]})

    def search(self, text, request_id, at=CHECK_AT):
        return self.desk.search({'request_id': request_id, 'subject': 's', 'text': text,
                                 'at': at, 'amount': 1, 'desk_grade': 3.0, 'limit': 4}, 'reader')

    def lexicon_generations(self):
        with self.desk.ledger.transaction() as tx:
            return [row['generation'] for row in tx.sql.execute(
                "SELECT generation FROM editions WHERE stream='lexicon' ORDER BY generation")]

    def order_rows(self):
        with self.desk.ledger.transaction() as tx:
            return tx.sql.execute('SELECT COUNT(*) AS n FROM withdrawal_orders').fetchone()['n']


class TestLexiconWithdrawal(WithdrawalScenario):
    def test_bad_correction_misroutes_before_withdrawal(self):
        wrong = self.search('夜班报关', 'before-bad', at=1780000700)
        self.assertEqual([d['identifier'] for d in wrong['customs_desks']], ['desk-south'])
        late_under_bad = self.search('夜班报关专窗', 'late-shadowed', at=1780000900)
        # 高优先级短短语的错指规则会盖住后签长叫法。
        self.assertEqual(late_under_bad['query']['replacements'], [[0, 4, 'south beta']])
        self.assertEqual([d['identifier'] for d in late_under_bad['customs_desks']], ['desk-south'])

    def test_adjudication_picks_narrow_scope_that_restores_all_registered_checks(self):
        report = self.desk.manage('withdraw', shared_phrase_order())
        self.assertEqual(report['status'], 'applied')
        self.assertFalse(report['duplicate'])
        self.assertEqual(report['lexicon']['generation'], 4)
        self.assertEqual(report['scope']['mode'], 'surgical_restore')
        # 只撤回错指映射。
        self.assertEqual([(r['source'], r['target']) for r in report['scope']['removed_rules']],
                         [('夜班报关', 'south beta')])
        # 补回更正前的正确映射。
        self.assertEqual([(r['source'], r['target']) for r in report['scope']['added_rules']],
                         [('夜班报关', 'north alpha')])
        # 后签叫法原样保留。
        self.assertIn(('夜班报关专窗', 'east gamma'),
                      [(r['source'], r['target']) for r in report['scope']['retained_rules']])
        by_text = {check['text']: check for check in report['checks']}
        self.assertTrue(all(check['conforms'] for check in report['checks']))
        self.assertEqual(by_text['夜班报关']['actual_top'], 'desk-north')
        self.assertEqual(by_text['夜班报关专窗']['actual_top'], 'desk-east')
        # 裁定矩阵保留了四种候选的核对证据，整版回退因丢掉后签叫法被否决。
        modes = {candidate['mode']: candidate for candidate in report['candidates']}
        self.assertFalse(modes['retain_all']['conforms'])
        self.assertFalse(modes['remove_correction']['conforms'])
        self.assertTrue(modes['surgical_restore']['conforms'])
        self.assertFalse(modes['restore_generation']['conforms'])
        blunt = {c['text']: c for c in modes['restore_generation']['checks']}
        self.assertEqual(blunt['夜班报关专窗']['actual_top'], 'desk-north')

    def test_new_lookups_are_corrected_after_withdrawal_takes_effect(self):
        self.desk.manage('withdraw', shared_phrase_order())
        corrected = self.search('夜班报关', 'after-correct')
        self.assertEqual([d['identifier'] for d in corrected['customs_desks']], ['desk-north'])
        self.assertEqual(corrected['query']['replacements'], [[0, 4, 'north alpha']])
        kept_alias = self.search('夜班报关专窗', 'after-late')
        self.assertEqual([d['identifier'] for d in kept_alias['customs_desks']], ['desk-east'])
        self.assertEqual(kept_alias['query']['replacements'], [[0, 6, 'east gamma']])
        # 生效时刻之前的历史查询仍读当时版本。
        historical = self.search('夜班报关', 'before-effect', at=1780000700)
        self.assertEqual([d['identifier'] for d in historical['customs_desks']], ['desk-south'])

    def test_same_order_retry_after_timeout_effects_once(self):
        order = shared_phrase_order()
        first = self.desk.manage('withdraw', order)
        self.assertEqual(first['lexicon']['generation'], 4)
        # 模拟超时后完全相同的重试（新事务、同一撤回单号）。
        retry = self.desk.manage('withdraw', json.loads(json.dumps(order)))
        self.assertTrue(retry['duplicate'])
        self.assertEqual(retry['order_id'], order['order_id'])
        self.assertEqual(retry['lexicon']['generation'], 4)
        self.assertEqual(self.order_rows(), 1)
        self.assertEqual(self.lexicon_generations(), [1, 2, 3, 4])
        # 进程内便捷入口与管理入口走同一幂等记录。
        again = self.desk.withdraw(dict(order))
        self.assertTrue(again['duplicate'])
        self.assertEqual(self.order_rows(), 1)

    def test_reused_order_id_with_different_payload_conflicts(self):
        self.desk.manage('withdraw', shared_phrase_order())
        with self.assertRaises(Problem) as raised:
            self.desk.manage('withdraw', shared_phrase_order(reason='amended scope'))
        self.assertEqual(raised.exception.code, 'withdrawal_order_conflict')
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(self.order_rows(), 1)

    def test_unverifiable_scope_is_rejected_without_persisting(self):
        order = shared_phrase_order(order_id='withdraw-999', expected_generation=3,
                                    effective_at=1780001300)
        order['checks'][0]['registered_desk'] = 'desk-ghost'
        with self.assertRaises(Problem) as raised:
            self.desk.manage('withdraw', order)
        self.assertEqual(raised.exception.code, 'withdrawal_scope_unresolved')
        self.assertEqual(raised.exception.status, 422)
        self.assertEqual(self.order_rows(), 0)
        self.assertEqual(self.lexicon_generations(), [1, 2, 3])
        # 同一单号修正核对项后可以重新提交。
        order['checks'][0]['registered_desk'] = 'desk-north'
        order['effective_at'] = 1780001400
        report = self.desk.manage('withdraw', order)
        self.assertEqual(report['scope']['mode'], 'surgical_restore')
        self.assertEqual(self.order_rows(), 1)

    def test_standalone_service_builds_its_own_lookup_probe(self):
        from quaybulletin.lexicon_withdrawal import LexiconWithdrawalService
        service = LexiconWithdrawalService(load_settings())
        order = shared_phrase_order(order_id='withdraw-standalone')
        with self.desk.ledger.transaction(writing=True) as tx:
            report = service.apply(tx, order)
        self.assertEqual(report['scope']['mode'], 'surgical_restore')
        self.assertEqual(report['edition']['generation'], 4)
        self.assertEqual(self.order_rows(), 1)

    def test_order_requires_registered_checks_and_generation(self):
        with self.assertRaises(Problem) as missing_checks:
            self.desk.manage('withdraw', {'order_id': 'o1', 'expected_generation': 3,
                                          'effective_at': 10, 'checks': []})
        self.assertEqual(missing_checks.exception.code, 'empty_withdrawal_checks')
        with self.assertRaises(Problem) as stale:
            self.desk.manage('withdraw', shared_phrase_order(expected_generation=99))
        self.assertEqual(stale.exception.code, 'stale_generation')

    def test_adjudicator_prefers_narrowest_conforming_candidate(self):
        from quaybulletin.lexicon_withdrawal.adjudication import shape_of
        from quaybulletin.declaration_intent.contracts import DeclarationIntentAlias

        order = WithdrawalOrder.read(shared_phrase_order())
        good = DeclarationIntentAlias('夜班报关', 'north alpha', 20, '*')
        bad = DeclarationIntentAlias('夜班报关', 'south beta', 40, '*')
        late = DeclarationIntentAlias('夜班报关专窗', 'east gamma', 30, '*')

        class Edition:
            def __init__(self, value, generation):
                self.value = value
                self.generation = generation

        head = Edition(shape_of([good, bad, late]), 3)
        correction = Edition(shape_of([bad]), 2)
        baseline = Edition(shape_of([good]), 1)

        def probe(check, rules, at):
            # 任何候选下登记核对都通过：裁定应选择最窄的可选范围。
            registered = check.registered[0]
            return ProbeOutcome((registered,), registered, 'counters_open', (), check.text, None, {})

        decision = adjudicate(order, head, correction, baseline, probe)
        self.assertEqual(decision.chosen.mode, 'remove_correction')
        self.assertTrue(all(candidate.conforms for candidate in decision.candidates))


class TestReceiptArchive(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sample = load_scenario()
        self.now = self.sample['query']['at']
        self.desk = NoticeDesk(Path(self.temp.name) / 'receipt.sqlite3', load_settings(), lambda: self.now)
        stage_initial(self.desk, self.sample)
        self.original = self.desk.search(self.sample['query'], 'reader')

    def test_archive_keeps_terms_and_counter_after_lexicon_update(self):
        self.assertEqual(self.original['customs_desks'][0]['identifier'], 'notice-north')
        self.assertEqual(self.original['query']['replacements'], [[0, 4, '夜间窗口']])
        # 词典规则换版后，在线回读按 TRAP-54 被拦下。
        self.desk.manage('lexicon', {'expected_generation': 1, 'effective_at': 1780000600, 'entries': [
            {'source': '夜班报关', 'target': '夜间窗口散货', 'priority': 40}]})
        self.now = 1780000700
        with self.assertRaises(Problem) as stale:
            self.desk.receipt('reader', 'first-look')
        self.assertEqual(stale.exception.code, 'edition_changed')
        # 原回执快照仍能查到当时用的叫法与柜台。
        archived = self.desk.receipt_archive('reader', 'first-look')
        self.assertEqual(archived['query']['replacements'], [[0, 4, '夜间窗口']])
        self.assertEqual(archived['customs_desks'][0]['identifier'], 'notice-north')
        self.assertEqual(archived['binding']['query_editions']['lexicon']['generation'], 1)
        with self.assertRaises(Problem) as foreign:
            self.desk.receipt_archive('other-reader', 'first-look')
        self.assertEqual(foreign.exception.code, 'receipt_missing')


def ask(site, route, body=None, token=None):
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(site + route, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urlopen(request, timeout=5) as result:
            return result.status, json.load(result)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


class TestWithdrawalHttp(WithdrawalScenario):
    def test_admin_route_auth_idempotency_and_archive_endpoint(self):
        with Service(('127.0.0.1', 0), self.desk, 'operator-secret', {'staff': 'reader-secret'}) as service:
            thread = Thread(target=service.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            site = 'http://127.0.0.1:' + str(service.server_port)
            try:
                routes = ask(site, '/routes')[1]['routes']
                self.assertIn('POST /api/admin/withdraw', routes)
                self.assertIn('GET /api/notice/receipt/archive?request_id=…', routes)
                self.assertEqual(ask(site, '/api/admin/withdraw', shared_phrase_order())[0], 401)
                self.assertEqual(ask(site, '/api/admin/withdraw', shared_phrase_order(), token='wrong')[0], 403)
                status, report = ask(site, '/api/admin/withdraw', shared_phrase_order(), token='operator-secret')
                self.assertEqual(status, 200, report)
                self.assertEqual(report['scope']['mode'], 'surgical_restore')
                status, replay = ask(site, '/api/admin/withdraw', shared_phrase_order(), token='operator-secret')
                self.assertEqual(status, 200)
                self.assertTrue(replay['duplicate'])
                # 撤回生效后的新查台并落回执。
                status, looked = ask(site, '/api/notice',
                                     {'request_id': 'http-after', 'subject': 's', 'text': '夜班报关',
                                      'at': CHECK_AT, 'amount': 1, 'desk_grade': 3.0, 'limit': 4})
                self.assertEqual(status, 200, looked)
                self.assertEqual(looked['customs_desks'][0]['identifier'], 'desk-north')
                status, archived = ask(site, '/api/notice/receipt/archive?request_id=http-after')
                self.assertEqual(status, 200, archived)
                self.assertEqual(archived['customs_desks'][0]['identifier'], 'desk-north')
                self.assertEqual(archived['query']['replacements'], [[0, 4, 'north alpha']])
                status, flagged = ask(site, '/api/notice/receipt?request_id=http-after&archive=1')
                self.assertEqual(status, 200, flagged)
                self.assertEqual(flagged['customs_desks'][0]['identifier'], 'desk-north')
            finally:
                service.shutdown()
                thread.join(timeout=2)


class TestWithdrawalCli(WithdrawalScenario):
    def test_load_withdraw_document_is_idempotent(self):
        order_path = Path(self.temp.name) / 'order.json'
        order_path.write_text(json.dumps(shared_phrase_order()), encoding='utf-8')
        import os
        env = os.environ | {'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')}
        command = [sys.executable, '-m', 'quaybulletin', '--db', str(self.db),
                   'load', 'withdraw', str(order_path)]
        first = subprocess.run(command, capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(first.returncode, 0, first.stderr)
        report = json.loads(first.stdout)
        self.assertEqual(report['scope']['mode'], 'surgical_restore')
        second = subprocess.run(command, capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(second.returncode, 0, second.stderr)
        replay = json.loads(second.stdout)
        self.assertTrue(replay['duplicate'])
        self.assertEqual(self.order_rows(), 1)


if __name__ == '__main__':
    unittest.main()
