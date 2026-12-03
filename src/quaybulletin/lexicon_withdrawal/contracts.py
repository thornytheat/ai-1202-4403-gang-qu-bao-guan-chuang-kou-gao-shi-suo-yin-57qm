"""词典更正撤回单的契约与入参校验。

撤回单描述一次针对词典更正（lexicon 版本）的撤回：登记的接办柜台是
核对查台结果的唯一基准，系统据此裁定撤回范围。
"""
from dataclasses import dataclass

from ..declaration_intent.contracts import DeclarationIntentAlias
from ..storage import Problem, as_object, key, many, number, whole


def first_named(raw, names):
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name]
    return None


def read_alias_rows(raw_rows, what):
    aliases = []
    for index, row in enumerate(many(raw_rows, what, 3000), 1):
        try:
            aliases.append(DeclarationIntentAlias.read(row))
        except Problem as error:
            raise Problem(error.code, f'{what} row {index}: {error.advisory_detail}', error.status) from None
    return tuple(aliases)


@dataclass(frozen=True)
class WithdrawalCheck:
    """一条“叫法 -> 登记接办柜台”的核对项。"""

    text: str
    registered: tuple[str, ...]
    match: str
    scope: str
    district: str | None
    category: str | None
    desk_grade: float | None
    amount: int
    limit: int
    at: int | None
    actor: str

    @classmethod
    def read(cls, raw, default_at=None, default_limit=4):
        row = as_object(raw, 'withdrawal check')
        text = key(first_named(row, ('text', 'phrase', 'source', 'query', 'term', 'name', 'call')), 'text', 420)
        registered_raw = first_named(row, ('registered_desk', 'expected_desk', 'receiving_desk',
                                          'accepting_desk', 'intake_desk', 'registered', 'expected', 'desk', 'counter'))
        if isinstance(registered_raw, str):
            registered = (key(registered_raw, 'registered_desk'),)
        elif isinstance(registered_raw, list) and registered_raw:
            registered = tuple(key(item, 'registered_desk') for item in many(registered_raw, 'registered', 64))
        else:
            raise Problem('invalid_registered_desk', 'each check needs the registered receiving desk')
        match = key(row.get('match', 'top'), 'match', 16)
        if match not in ('top', 'contains'):
            raise Problem('unknown_check_match', 'match must be top or contains')
        scope = key(row.get('scope', '*'), 'scope')
        district = key(row['district'], 'district') if row.get('district') else None
        category = key(row['category'], 'category') if row.get('category') else None
        desk_grade = number(row['desk_grade'], 'desk_grade') if row.get('desk_grade') is not None else None
        amount = whole(row.get('amount', 1), 'amount', 1, 100_000)
        limit = whole(row.get('limit', default_limit), 'limit', 1, 64)
        at_value = row.get('at', row.get('check_at'))
        at = whole(at_value, 'at') if at_value is not None else default_at
        actor = key(row.get('actor', 'operator'), 'actor')
        return cls(text, registered, match, scope, district, category, desk_grade, amount, limit, at, actor)

    def probe_form(self):
        form = {'request_id': 'withdrawal-probe', 'subject': 'withdrawal-adjudication',
                'text': self.text, 'scope': self.scope, 'amount': self.amount, 'limit': self.limit}
        if self.district is not None:
            form['district'] = self.district
        if self.category is not None:
            form['category'] = self.category
        if self.desk_grade is not None:
            form['desk_grade'] = self.desk_grade
        return form


@dataclass(frozen=True)
class WithdrawalOrder:
    order_id: str
    expected_generation: int
    effective_at: int
    correction_generation: int | None
    baseline_generation: int | None
    correction_entries: tuple[DeclarationIntentAlias, ...]
    restore_entries: tuple[DeclarationIntentAlias, ...]
    checks: tuple[WithdrawalCheck, ...]
    reason: str | None

    @classmethod
    def read(cls, raw):
        form = as_object(raw, 'withdrawal order')
        order_id = key(first_named(form, ('order_id', 'withdrawal_id', 'withdraw_id', 'ticket_id', 'id')),
                       'order_id', 120)
        expected = whole(first_named(form, ('expected_generation', 'base_generation', 'expected_lexicon_generation')),
                         'expected_generation')
        effective = whole(first_named(form, ('effective_at', 'effective_time', 'effective')), 'effective_at')
        correction = first_named(form, ('correction_generation', 'correction'))
        if isinstance(correction, dict):
            correction = correction.get('generation')
        correction_generation = whole(correction, 'correction_generation', 1) if correction is not None else None
        baseline = first_named(form, ('baseline_generation', 'target_generation', 'restore_generation'))
        if baseline is None and correction_generation is not None and correction_generation >= 1:
            baseline = correction_generation - 1
        baseline_generation = whole(baseline, 'baseline_generation', 0) if baseline is not None else None
        correction_entries = read_alias_rows(
            first_named(form, ('entries', 'correction_entries', 'withdraw_entries', 'removed_entries', 'rules')) or [],
            'correction entries')
        restore_entries = read_alias_rows(
            first_named(form, ('restore_entries', 'replacement_entries', 'restored_entries')) or [],
            'restore entries')
        checks_raw = many(form.get('checks'), 'checks', 64)
        if not checks_raw:
            raise Problem('empty_withdrawal_checks', 'a withdrawal order needs at least one registered-desk check')
        checks = tuple(WithdrawalCheck.read(row, default_at=effective) for row in checks_raw)
        reason = key(form['reason'], 'reason', 400) if form.get('reason') else None
        return cls(order_id, expected, effective, correction_generation, baseline_generation,
                   correction_entries, restore_entries, checks, reason)
