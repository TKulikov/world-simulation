"""Сценарное сжатие архива детального журнала внутри сохранения (18.3)."""

import base64
from collections import Counter
import json
import zlib

from world_simulation.core.model import integer, require
from world_simulation.core.persistence import checkpoint, fingerprint


DEFAULTS = {'keep_turns': 8, 'milestone_every': 10}


def validate_archive_rules(data):
    require(isinstance(data, dict) and set(data) <= {'keep_turns', 'milestone_every', 'note'},
            'archive: допустимы keep_turns, milestone_every и необязательный note')
    require('note' not in data or isinstance(data['note'], str), 'archive.note: строка')
    cfg = {**DEFAULTS, **{k: data[k] for k in ('keep_turns', 'milestone_every') if k in data}}
    require(integer(cfg['keep_turns'], 1) and integer(cfg['milestone_every'], 1),
            'archive: keep_turns и milestone_every — целые >= 1')
    return cfg


def _losses_sum(entries):
    total = 0
    for e in entries:
        if e['kind'] in ('battle', 'contact') and e.get('troop_losses'):
            for per_unit in e['troop_losses'].values():
                if isinstance(per_unit, dict):
                    total += sum(v for v in per_unit.values() if type(v) is int)
    return total


def _summary_row(record):
    kinds = Counter(e['kind'] for e in record['entries'])
    wars = {wk: row['status'] for wk, row in record['state'].get('wars', {}).items()}
    return {
        'turn': record['turn'], 'end': record['end'], 'archived': True,
        'kinds': dict(sorted(kinds.items())), 'troop_losses': _losses_sum(record['entries']),
        **({'wars': wars} if wars else {}),
        'state_hash': fingerprint(record['state']),
    }


def build_archive_save(doc, rules):
    if doc['version'] not in (2, 3):
        return doc
    completed = doc['turn'] - int('planning' in doc)
    cutoff = completed - rules['keep_turns']
    if cutoff < 1:
        return doc
    journal = doc['journal']
    archived = journal[:cutoff]
    window = journal[cutoff:]
    summary_rows = [_summary_row(r) for r in archived]
    milestones = [row for row in summary_rows
                  if row['turn'] % rules['milestone_every'] == 0 or row['turn'] == cutoff]
    raw = json.dumps(archived, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    packed = base64.b64encode(zlib.compress(raw, 9)).decode('ascii')
    arc = {
        'format': 1,
        'cutoff_turn': cutoff,
        'keep_turns': rules['keep_turns'],
        'milestone_every': rules['milestone_every'],
        'archived_hash': fingerprint(archived),
        'milestones_hash': fingerprint(milestones),
        'milestones': milestones,
        'packed_journal': packed,
    }
    payload = {k: v for k, v in doc.items() if k not in ('checksum', 'version')}
    payload['journal'] = summary_rows + window
    payload['archive'] = arc
    return checkpoint(payload)


def expand_archive_data(data):
    """Проверяет внутренние хеши архива и сводные строки, возвращает data с полным журналом."""
    arc = data['archive']
    require(isinstance(arc, dict) and arc.get('format') == 1
            and isinstance(arc.get('cutoff_turn'), int) and arc['cutoff_turn'] >= 1
            and integer(arc.get('keep_turns'), 1) and integer(arc.get('milestone_every'), 1)
            and isinstance(arc.get('packed_journal'), str)
            and isinstance(arc.get('archived_hash'), str)
            and isinstance(arc.get('milestones_hash'), str)
            and isinstance(arc.get('milestones'), list),
            'Некорректная запись архива в сохранении')
    cutoff = arc['cutoff_turn']
    journal = data['journal']
    require(cutoff < len(journal) and all(isinstance(r, dict) and r.get('archived') is True for r in journal[:cutoff]),
            'Сводные строки архива не совпадают с cutoff_turn')
    try:
        raw = zlib.decompress(base64.b64decode(arc['packed_journal'].encode('ascii'), validate=True))
        archived = json.loads(raw.decode('utf-8'))
    except Exception as exc:
        raise ValueError(f'Архив журнала повреждён или подменён: {exc}') from exc
    require(isinstance(archived, list) and len(archived) == cutoff
            and [r.get('turn') for r in archived] == list(range(1, cutoff + 1)),
            'Распакованный архив журнала не покрывает ходы 1..cutoff_turn')
    require(fingerprint(archived) == arc['archived_hash'],
            'Хеш архивного журнала не совпадает при загрузке')
    expected_summary = [_summary_row(r) for r in archived]
    require(journal[:cutoff] == expected_summary, 'Сводные строки журнала расходятся с архивом')
    expected_milestones = [row for row in expected_summary
                           if row['turn'] % arc['milestone_every'] == 0 or row['turn'] == cutoff]
    require(arc['milestones'] == expected_milestones
            and fingerprint(expected_milestones) == arc['milestones_hash'],
            'Рубежные снимки архива расходятся с расчётом или хешем')
    window = journal[cutoff:]
    expanded = {k: v for k, v in data.items() if k != 'archive'}
    expanded['journal'] = archived + window
    return checkpoint({k: v for k, v in expanded.items() if k != 'checksum'})
