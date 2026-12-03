"""撤回裁定使用的真实查台试算器。

在不追加词典版本、不写回执的前提下，用候选规则集在当前事务上跑一遍
与正式查询相同的目录准入、词典改写、检索、特征与柜台裁决管线，返回
实际首台与全部选中柜台，供撤回范围核对。
"""
from ..bulletin_editions.service import BulletinEditionsCatalog
from ..counter_selection.service import CounterSelectionDeskDecision
from ..declaration_intent.service import DeclarationIntentRewriter
from ..desk_postings.service import DeskPostingsFinder
from ..queue_estimates.service import QueueEstimatesObservations
from ..storage import Edition, fingerprint
from ..terminal_opening.contracts import TerminalOpeningDemand
from ..terminal_opening.service import TerminalOpeningRestrictions
from .adjudication import ProbeOutcome


class LexiconLookupProbe:
    def __init__(self, settings, rewriter=None, catalog=None, policies=None,
                 finder=None, features=None, decider=None):
        self.settings = settings
        self.rewriter = rewriter or DeclarationIntentRewriter()
        self.catalog = catalog or BulletinEditionsCatalog()
        self.policies = policies or TerminalOpeningRestrictions(settings)
        self.finder = finder or DeskPostingsFinder(settings)
        self.features = features or QueueEstimatesObservations(settings)
        self.decider = decider or CounterSelectionDeskDecision(settings)

    def run(self, terminal_book_transaction, check, rules, at):
        form = check.probe_form()
        parties = TerminalOpeningDemand.read(form, check.actor)
        catalog_marker, counter_entries = self.catalog.at(terminal_book_transaction, at)
        candidate_edition = Edition('lexicon', 0, at, fingerprint(list(rules)), list(rules))
        parameters = self.rewriter.prepare(
            terminal_book_transaction, {'text': check.text, 'scope': check.scope}, at, (),
            lexicon_edition=candidate_edition)
        accepted = self.policies.apply(terminal_book_transaction, counter_entries, parameters, parties, at)
        paths = {'catalog': catalog_marker, 'restrictions': accepted.edition,
                 'lexicon': parameters.edition}
        discovered = self.finder.search(parameters, accepted.accepted, paths)
        index = {element.desk_code: element for element in accepted.accepted}
        possible = tuple(index[hit.desk_code] for hit in discovered.matches)
        epoch, slip_features = self.features.at(terminal_book_transaction, possible, at)
        versions = paths | {'observations': epoch}
        probe_form = {'limit': check.limit, 'subject': 'withdrawal-adjudication',
                      'request_id': 'withdrawal-probe'}
        picked = self.decider.choose(possible, discovered.matches, slip_features, parameters,
                                     parties, probe_form, at, (), None)
        actual = tuple(line.candidate.desk_code for line in picked.lines)
        return ProbeOutcome(actual=actual, top=actual[0] if actual else None, status=picked.status,
                            replacements=tuple(parameters.replacements), rewritten=parameters.text,
                            recall_reason=discovered.reason, rejected=dict(accepted.reasons))
