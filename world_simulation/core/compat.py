"""Слой совместимости прежних сценарных имён и снимков с универсальной моделью.

Единственный модуль движка, где хранятся сеттинговые литералы старых форматов.
"""

from copy import deepcopy


LEGACY_SCALE_NAMES = frozenset({'continental', 'regional', 'hex', 'pf2e'})
LEGACY_EXTRACT_RESOURCES = frozenset({'crystal', 'dead_crystal', 'singularity'})
LEGACY_SOURCE_STATE_KEY = 'mana'
LEGACY_SOURCES_FIELD = 'mana_sources'
LEGACY_SPEND_EVENT = 'mana_spent'
LEGACY_SPEND_TEXT = 'Израсходована мана источника'
LEGACY_SOURCE_VIEW_KEY = 'mana'
LEGACY_ACTION_SOURCE_FIELD = 'mana'
GENERIC_SOURCE_COST_FIELD = 'source_cost'
LEGACY_DOMAIN_DARK = 'darkness'
LEGACY_DOMAIN_ROAMING = 'roaming'


def legacy_tactical_scale() -> str:
    return 'pf2e'


def legacy_kit_resource() -> str:
    return 'singularity'


def legacy_resource_state_key() -> str:
    return LEGACY_SOURCE_STATE_KEY


def legacy_source_view_key() -> str:
    return LEGACY_SOURCE_VIEW_KEY


def legacy_action_source_key() -> str:
    return LEGACY_ACTION_SOURCE_FIELD


def legacy_sources_field() -> str:
    return LEGACY_SOURCES_FIELD


def has_resource_blocks(data: dict) -> bool:
    return bool({'mines', LEGACY_SOURCES_FIELD, 'resource_sources'} & data.keys())


def default_domain_kind() -> str:
    return LEGACY_DOMAIN_DARK


def source_spend_event(generic: bool) -> str:
    return 'source_spent' if generic else LEGACY_SPEND_EVENT


def source_spend_text(generic: bool) -> str:
    return 'Израсходован ресурс источника' if generic else LEGACY_SPEND_TEXT


def source_loss_text(generic: bool) -> str:
    return 'Истощён ресурс источника' if generic else 'Истощена мана источника'


def site_source_id(record: dict):
    return record.get('source') or record.get(LEGACY_SOURCE_STATE_KEY)


def parse_crisis_payload(row: dict) -> dict:
    payload = deepcopy(row)
    if 'source_loss' in payload:
        loss = payload.pop('source_loss')
        merged = dict(loss or {})
        merged.update(payload.get('mana_loss') or {})
        payload['mana_loss'] = merged
    return payload


def normalize_action_payload(entry: dict) -> dict:
    payload = dict(entry)
    if GENERIC_SOURCE_COST_FIELD in payload:
        cost = payload.pop(GENERIC_SOURCE_COST_FIELD)
        merged = dict(payload.get(LEGACY_ACTION_SOURCE_FIELD) or {})
        merged.update(cost)
        payload[LEGACY_ACTION_SOURCE_FIELD] = merged
    return payload


_GENERIC_DOMAIN_TEXTS = {
    'weaken': 'Ослаблены внешние ограничения сущности.',
    'release': 'Ограничения сущности разрушены.',
    'containment_start': 'Начато воздействие на внешние ограничения.',
    'strike': 'Удар в районе ',
    'enter': 'Перемещение в район ',
    'move_prefix': 'Начат переход к району ',
    'move_suffix': '.',
    'spread': 'Распространение достигло района ',
    'raid': 'Сущность разоряет район ',
    'drain_text': 'Истощён запас источника в области сущности',
    'drain_kind': 'crisis_effect',
}


def domain_profile(definition: dict) -> dict:
    kind = definition.get('kind', LEGACY_DOMAIN_DARK)
    custom = definition.get('behavior') or {}
    if kind == LEGACY_DOMAIN_DARK and not custom:
        return {
            'primary': True,
            'spread': True,
            'contained_start': True,
            'track_location': False,
            'drain_sources': True,
            'detailed_journeys': True,
            'affected_mode': 'covered',
            'report_kind': 'darkness_event',
            'fixed_report_delay': 1,
            'spread_flags': ['ancient', 'spill_passage'],
            'texts': {
                'weaken': 'Антимана аватара ослабила сохранившиеся связи древней системы в подземелье.',
                'release': 'Аватар разрушил оставшиеся сдерживающие конструкции.',
                'containment_start': 'Аватар направил антиману на уцелевшие конструкции в подземелье.',
                'strike': 'Аватар атаковал живых в районе ',
                'enter': 'Аватар вошёл в район ',
                'move_prefix': 'Аватар начал переход к району ',
                'move_suffix': '',
                'spread': 'Разлив достиг района ',
                'raid': 'Тени разоряют район ',
                'drain_text': 'Разлив истощил местный запас маны',
                'drain_kind': 'crisis_effect',
            },
        }
    if kind == LEGACY_DOMAIN_ROAMING and not custom:
        return {
            'primary': False,
            'spread': False,
            'contained_start': False,
            'track_location': True,
            'drain_sources': False,
            'detailed_journeys': False,
            'affected_mode': 'position',
            'report_kind': 'mobile_threat',
            'fixed_report_delay': None,
            'spread_flags': [],
            'texts': {
                'weaken': 'Антимана аватара ослабила сохранившиеся связи древней системы в подземелье.',
                'release': 'Аватар разрушил оставшиеся сдерживающие конструкции.',
                'containment_start': 'Аватар направил антиману на уцелевшие конструкции в подземелье.',
                'strike': 'Угроза нанесла удар в районе ',
                'enter': 'Угроза вышла к району ',
                'move_prefix': 'Начат переход к району ',
                'move_suffix': '.',
                'spread': 'Разлив достиг района ',
                'raid': 'Угроза разоряет район ',
                'drain_text': 'Разлив истощил местный запас маны',
                'drain_kind': 'crisis_effect',
            },
        }
    bool_keys = ('primary', 'spread', 'contained_start', 'track_location',
                 'drain_sources', 'detailed_journeys')
    allowed_keys = set(bool_keys) | {'affected_mode', 'report_kind', 'report_delay', 'spread_flags', 'texts'}
    from world_simulation.core.model import integer, require
    require(isinstance(custom, dict) and set(custom) <= allowed_keys
            and all(isinstance(custom[k], bool) for k in bool_keys if k in custom)
            and ('affected_mode' not in custom or custom['affected_mode'] in ('covered', 'position'))
            and ('report_kind' not in custom or isinstance(custom['report_kind'], str) and custom['report_kind'])
            and ('report_delay' not in custom or custom['report_delay'] is None
                 or integer(custom['report_delay'], 1))
            and ('spread_flags' not in custom or isinstance(custom['spread_flags'], list)
                 and all(isinstance(flag, str) and flag for flag in custom['spread_flags']))
            and ('texts' not in custom or isinstance(custom['texts'], dict)
                 and set(custom['texts']) <= set(_GENERIC_DOMAIN_TEXTS)
                 and all(isinstance(v, str) and v for v in custom['texts'].values())),
            f'{kind}: некорректный блок behavior мобильного домена')
    profile = {
        'primary': bool(custom.get('primary', False)),
        'spread': bool(custom.get('spread', False)),
        'contained_start': bool(custom.get('contained_start', False)),
        'track_location': bool(custom.get('track_location', True)),
        'drain_sources': bool(custom.get('drain_sources', False)),
        'detailed_journeys': bool(custom.get('detailed_journeys', False)),
        'affected_mode': custom.get('affected_mode', 'position'),
        'report_kind': custom.get('report_kind', 'mobile_entity'),
        'fixed_report_delay': custom.get('report_delay'),
        'spread_flags': list(custom.get('spread_flags', [])),
        'texts': {**_GENERIC_DOMAIN_TEXTS, **(custom.get('texts') or {})},
    }
    return profile
