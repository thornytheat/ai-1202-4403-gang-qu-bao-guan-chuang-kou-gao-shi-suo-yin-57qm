"""词典更正撤回：核对登记接办柜台并裁定撤回范围。"""

from .adjudication import Adjudication, CheckVerdict, ProbeOutcome, ScopeCandidate, adjudicate
from .contracts import WithdrawalCheck, WithdrawalOrder
from .probe import LexiconLookupProbe
from .service import LexiconWithdrawalService

__all__ = ('LexiconWithdrawalService', 'LexiconLookupProbe', 'WithdrawalOrder', 'WithdrawalCheck',
           'adjudicate', 'Adjudication', 'ScopeCandidate', 'CheckVerdict', 'ProbeOutcome')
