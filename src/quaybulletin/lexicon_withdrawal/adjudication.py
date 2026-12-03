"""按查台结果与登记接办柜台的核对结果裁定撤回范围。

候选撤回范围按“爆炸半径”从小到大枚举：

1. ``remove_correction`` —— 仅移除被认定为更正内容的词典映射；
2. ``surgical_restore`` —— 在移除错指映射的同时，补回更正前同叫法的
   有效映射，并保留误改后另签、且能独立指向正确柜台的叫法；
3. ``restore_generation`` —— 整版回退到更正前代词典（会一并丢掉后签
   叫法，只有在它是唯一可行范围时才采用）。

每个候选都通过真实查台管线试算，只有全部核对项都符合登记柜台的候选
才可能中选；中选者取枚举顺序中最窄的一个。
"""
from dataclasses import dataclass

from ..declaration_intent.contracts import DeclarationIntentAlias
from ..declaration_intent.phrases import compile_rules, token_values
from ..storage import Problem
from .contracts import WithdrawalOrder


@dataclass(frozen=True)
class ProbeOutcome:
    actual: tuple[str, ...]
    top: str | None
    status: str
    replacements: tuple[tuple[int, int, str], ...]
    rewritten: str
    recall_reason: str | None
    rejected: dict


@dataclass(frozen=True)
class CheckVerdict:
    text: str
    registered: tuple[str, ...]
    match: str
    at: int
    actual: tuple[str, ...]
    top: str | None
    conforms: bool
    replacements: tuple[tuple[int, int, str], ...]
    rewritten: str
    status: str
    recall_reason: str | None

    def describe(self):
        return {'text': self.text, 'at': self.at, 'registered_desk': list(self.registered),
                'match': self.match, 'actual_desks': list(self.actual), 'actual_top': self.top,
                'conforms': self.conforms, 'rewritten': self.rewritten,
                'replacements': [list(span) for span in self.replacements],
                'outcome': self.status, 'recall_reason': self.recall_reason}


@dataclass(frozen=True)
class ScopeCandidate:
    mode: str
    rules: tuple[dict, ...]
    removed: tuple[dict, ...]
    added: tuple[dict, ...]
    checks: tuple[CheckVerdict, ...] = ()
    conforms: bool = False

    def describe(self):
        return {'mode': self.mode, 'conforms': self.conforms,
                'removed_rules': list(self.removed), 'added_rules': list(self.added),
                'checks': [check.describe() for check in self.checks]}


@dataclass(frozen=True)
class Adjudication:
    chosen: ScopeCandidate
    candidates: tuple[ScopeCandidate, ...]
    chosen_checks: tuple[CheckVerdict, ...]
    retained_rules: tuple[dict, ...]

    def scope_report(self):
        report = {'mode': self.chosen.mode,
                  'removed_rules': list(self.chosen.removed),
                  'added_rules': list(self.chosen.added),
                  'retained_rules': list(self.retained_rules)}
        # 语义别名，便于按“撤回/补正/保留”核对裁定结果。
        report.update({'withdrawn_rules': report['removed_rules'],
                       'restored_rules': report['added_rules'],
                       'kept_rules': report['retained_rules']})
        return report


def mapping_key(rule):
    """同一映射内容（作用域、源叫法、目标叫法）视为同一条更正行。"""
    return rule.scope, rule.source, rule.target


def signature(rule):
    return rule.scope, token_values(rule.source)


def rule_ref(rule):
    return {'scope': rule.scope, 'source': rule.source, 'target': rule.target, 'priority': rule.priority}


def shape_of(aliases):
    return tuple(rule_ref(rule) for rule in compile_rules(tuple(aliases)))


def aliases_of(shape):
    return tuple(DeclarationIntentAlias(**row) for row in (shape or ()))


def shape_mapping_keys(shape):
    return {(row['scope'], row['source'], row['target']) for row in shape}


def check_conforms(check, outcome):
    if not outcome.actual:
        return False
    if check.match == 'contains':
        return any(desk in check.registered for desk in outcome.actual)
    return outcome.top in check.registered


def run_checks(checks, rules, probe):
    verdicts = []
    for check in checks:
        if check.at is None:
            raise Problem('check_time_required', f'check for {check.text!r} needs an effective time')
        outcome = probe(check, rules, check.at)
        verdicts.append(CheckVerdict(
            check.text, check.registered, check.match, check.at, outcome.actual, outcome.top,
            check_conforms(check, outcome), outcome.replacements, outcome.rewritten,
            outcome.status, outcome.recall_reason))
    return tuple(verdicts)


def build_candidates(order, head_edition, correction_edition, baseline_edition):
    head = aliases_of(head_edition.value)
    correction = aliases_of(correction_edition.value) if correction_edition is not None else ()
    baseline = aliases_of(baseline_edition.value) if baseline_edition is not None else ()

    bad_keys = {mapping_key(rule) for rule in correction}
    bad_keys.update(mapping_key(rule) for rule in order.correction_entries)

    correction_by_signature = {signature(rule): rule for rule in compile_rules(correction)}
    baseline_by_signature = {signature(rule): rule for rule in compile_rules(baseline)}
    changed_signatures = set()
    for sig, corrected in correction_by_signature.items():
        prior = baseline_by_signature.get(sig)
        if prior is None or mapping_key(prior) != mapping_key(corrected):
            changed_signatures.add(sig)

    removed = tuple(rule_ref(rule) for rule in head if mapping_key(rule) in bad_keys)
    kept_rules = tuple(rule for rule in head if mapping_key(rule) not in bad_keys)
    remove_shape = shape_of(kept_rules)
    remove_shape_keys = shape_mapping_keys(remove_shape)

    candidates = []

    def add(mode, aliases, removed_refs, added_refs=()):
        candidates.append(ScopeCandidate(mode=mode, rules=shape_of(aliases),
                                         removed=tuple(removed_refs), added=tuple(added_refs)))

    # 0. 原样保留：只作为裁定证据，不作为可选中的撤回范围。
    add('retain_all', head, ())
    # 1. 最窄范围：只摘除被指认的更正映射。
    add('remove_correction', kept_rules, removed)
    # 2. 外科式回退：摘除错指映射，补回更正前同叫法映射与工单显式补正，
    #    其余当前规则（含后签叫法）原样保留。
    restored = [rule for rule in baseline if signature(rule) in changed_signatures]
    restored.extend(order.restore_entries)
    surgical_aliases = kept_rules + tuple(restored)
    surgical_shape = shape_of(surgical_aliases)
    added_refs = tuple(row for row in surgical_shape
                       if (row['scope'], row['source'], row['target']) not in remove_shape_keys)
    add('surgical_restore', surgical_aliases, removed, added_refs)
    # 3. 整版回退到更正前代：会连带撤掉后签叫法。
    add('restore_generation', baseline, (), tuple(rule_ref(rule) for rule in compile_rules(baseline)))

    return tuple(candidates), head


def adjudicate(order: WithdrawalOrder, head_edition, correction_edition, baseline_edition, probe):
    candidates, head = build_candidates(order, head_edition, correction_edition, baseline_edition)
    evaluated = []
    for candidate in candidates:
        verdicts = run_checks(order.checks, candidate.rules, probe)
        conforms = all(verdict.conforms for verdict in verdicts)
        evaluated.append(ScopeCandidate(candidate.mode, candidate.rules, candidate.removed,
                                         candidate.added, verdicts, conforms))

    selectable = ('remove_correction', 'surgical_restore', 'restore_generation')
    chosen = next((candidate for candidate in evaluated
                   if candidate.mode in selectable and candidate.conforms), None)
    if chosen is None:
        failures = [{'mode': candidate.mode, 'conforms': candidate.conforms,
                     'failures': [check.text for check in candidate.checks if not check.conforms]}
                    for candidate in evaluated]
        raise Problem('withdrawal_scope_unresolved',
                       'no withdrawal scope makes every registered desk check conform: '
                       + str(failures), 422)

    chosen_keys = shape_mapping_keys(chosen.rules)
    retained = tuple(rule_ref(rule) for rule in head if mapping_key(rule) in chosen_keys)
    return Adjudication(chosen=chosen, candidates=tuple(evaluated),
                        chosen_checks=chosen.checks, retained_rules=retained)
