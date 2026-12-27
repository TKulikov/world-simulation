"""Инкрементальный индекс завершённых записей журнала по виду события (без сканирования истории)."""


class JournalIndex:
    """Достраивает индекс только по новым записям sim.journal; не входит в снимок."""

    def __init__(self, sim):
        self.sim = sim
        self.cursor = 0
        self.by_kind = {}

    def sync(self):
        journal = self.sim.journal
        cursor = self.cursor
        while cursor < len(journal):
            record = journal[cursor]
            turn = record['turn']
            for idx, entry in enumerate(record['entries']):
                self.by_kind.setdefault(entry['kind'], []).append((turn, idx, entry))
            cursor += 1
        self.cursor = cursor

    def for_kinds(self, kinds, ordered=False):
        self.sync()
        if isinstance(kinds, str):
            return self.by_kind.get(kinds, [])
        rows = []
        for kind in kinds:
            bucket = self.by_kind.get(kind)
            if bucket:
                rows.extend(bucket)
        if ordered and len(kinds) > 1:
            rows.sort(key=lambda item: (item[0], item[1]))
        return rows


def get_journal_index(sim) -> JournalIndex:
    idx = getattr(sim, '_journal_index', None)
    if idx is None:
        idx = JournalIndex(sim)
        sim._journal_index = idx
    return idx
