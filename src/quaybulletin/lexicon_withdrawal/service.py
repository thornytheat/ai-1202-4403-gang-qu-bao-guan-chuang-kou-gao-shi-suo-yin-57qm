"""词典更正撤回单的签发与幂等重试。

同一 ``order_id`` 的撤回单无论重试多少次（包括客户端超时后的重试），
词典版本只追加一次、裁定结果只记录一次；载荷不同则按冲突拒绝。
"""
import json

from ..storage import Problem, fingerprint
from .adjudication import adjudicate
from .contracts import WithdrawalOrder
from .probe import LexiconLookupProbe


class LexiconWithdrawalService:
    def __init__(self, settings, probe=None, clock=None):
        self.settings = settings
        # 未注入查台器时，服务自带一套与 NoticeDesk 相同的管线协作者，
        # 因此也可以在测试中直接用 ledger 事务调用 apply。
        self.probe = probe if probe is not None else LexiconLookupProbe(settings).run
        self.clock = clock

    def _now(self):
        return self.clock() if self.clock else 0

    def apply(self, journal, dispatch_form):
        order = WithdrawalOrder.read(dispatch_form)
        digest = fingerprint(dispatch_form)

        previous = journal.withdrawal_order(order.order_id)
        if previous is not None:
            if previous['request_digest'] != digest:
                raise Problem('withdrawal_order_conflict',
                              f'withdrawal order {order.order_id} was already filed with different content', 409)
            recorded = json.loads(previous['result'])
            return dict(recorded, duplicate=True, recorded_at=previous['happened'])

        head = journal.edition('lexicon')
        if order.expected_generation != head.generation:
            raise Problem('stale_generation', f'lexicon head is {head.generation}', 409)

        correction_edition = None
        if order.correction_generation is not None:
            correction_edition = journal.edition('lexicon', generation=order.correction_generation)
            if correction_edition.generation == 0:
                raise Problem('unknown_generation', f'lexicon generation {order.correction_generation}', 404)

        baseline_edition = None
        if order.baseline_generation is not None:
            baseline_edition = journal.edition('lexicon', generation=order.baseline_generation)
            if baseline_edition.generation == 0 and order.baseline_generation != 0:
                raise Problem('unknown_generation', f'lexicon generation {order.baseline_generation}', 404)

        if self.probe is None:
            raise Problem('withdrawal_probe_unavailable', 'desk lookup probe is not wired', 500)

        def probe(check, rules, at):
            return self.probe(journal, check, rules, at)

        decision = adjudicate(order, head, correction_edition, baseline_edition, probe)
        applied = journal.append('lexicon', order.expected_generation, order.effective_at,
                                 list(decision.chosen.rules))

        report = {
            'order_id': order.order_id,
            'status': 'applied',
            'duplicate': False,
            'effective_at': order.effective_at,
            'edition': applied.marker,
            'lexicon': applied.marker,
            'scope': decision.scope_report(),
            'checks': [check.describe() for check in decision.chosen_checks],
            'verifications': [check.describe() for check in decision.chosen_checks],
            'candidates': [candidate.describe() for candidate in decision.candidates],
            'reason': order.reason,
        }
        journal.save_withdrawal_order(order.order_id, digest, 'applied', self._now(), report)
        return report
