"""Универсальное развитие знаний и возможностей: проекты, открытия, распространение и захват центров."""

from dataclasses import replace
import random

from world_simulation.core.model import integer, require


class Knowledge:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'projects', 'initial_known', 'locked_effects', 'locked_recipes', 'site_tags',
            'channels', 'espionage', 'capture',
        }, 'knowledge: неизвестные поля блока')
        require(sim.council is not None, 'knowledge требует actors (council) для учёта владельцев знаний и пулов')
        self.actors = sorted(sim.council.resources)

        locked_eff = data.get('locked_effects', [])
        require(isinstance(locked_eff, list) and len(set(locked_eff)) == len(locked_eff)
                and (not locked_eff or sim.effects is not None)
                and all(e in (sim.effects.defs if sim.effects is not None else {}) for e in locked_eff),
                'knowledge.locked_effects: неизвестные эффекты сценария')
        self.locked_effects = sorted(locked_eff)
        locked_rec = data.get('locked_recipes', [])
        require(isinstance(locked_rec, list) and len(set(locked_rec)) == len(locked_rec)
                and (not locked_rec or sim.recipes is not None)
                and all(r in (sim.recipes.recipes if sim.recipes is not None else {}) for r in locked_rec),
                'knowledge.locked_recipes: неизвестные рецепты сценария')
        self.locked_recipes = sorted(locked_rec)

        self.site_tags = data.get('site_tags', {})
        require(isinstance(self.site_tags, dict) and set(self.site_tags) <= set(sim.nodes)
                and all(isinstance(tags, list) and all(isinstance(t, str) and t for t in tags)
                        for tags in self.site_tags.values()),
                'knowledge.site_tags: списки тегов для узлов карты')

        projects = data.get('projects')
        require(isinstance(projects, dict) and projects, 'knowledge.projects: нужен непустой объект проектов')
        self.projects = {}
        for pkey, row in sorted(projects.items()):
            require(isinstance(pkey, str) and pkey and isinstance(row, dict) and set(row) <= {
                'owner', 'node', 'cost', 'duration', 'starts', 'requires_tags', 'requires_skill', 'result',
            }, f'knowledge.projects.{pkey}: неверные поля проекта')
            owner = row.get('owner')
            node = row.get('node')
            cost = row.get('cost', {})
            duration = row.get('duration', 1)
            starts = row.get('starts', 1)
            rtags = row.get('requires_tags', [])
            rskill = row.get('requires_skill')
            result = row.get('result', {})
            require(owner in self.actors and (node is None or node in sim.nodes)
                    and isinstance(cost, dict) and all(isinstance(r, str) and r in sim.council.resources[owner]
                                                      and integer(v, 1) for r, v in cost.items())
                    and integer(duration, 1) and integer(starts, 1)
                    and isinstance(rtags, list) and all(isinstance(t, str) and t for t in rtags),
                    f'knowledge.projects.{pkey}: неверные owner/node/cost/сроки')
            if rskill is not None:
                require(isinstance(rskill, dict) and set(rskill) == {'skill', 'min_workers'}
                        and sim.labor is not None and rskill['skill'] in sim.labor.skills
                        and integer(rskill.get('min_workers'), 1) and node is not None,
                        f'knowledge.projects.{pkey}.requires_skill: нужен labor и узел проекта')
            self._validate_result(pkey, owner, result)
            self.projects[pkey] = {
                'owner': owner, 'node': node, 'cost': dict(sorted(cost.items())), 'duration': duration,
                'starts': starts, 'requires_tags': sorted(rtags), 'requires_skill': rskill,
                'result': self._clean_result(result),
            }

        init_known = data.get('initial_known', {})
        require(isinstance(init_known, dict) and set(init_known) <= set(self.actors)
                and all(isinstance(lst, list) and all(p in self.projects for p in lst) and len(set(lst)) == len(lst)
                        for lst in init_known.values()),
                'knowledge.initial_known: неверные известные проекты')

        channels = data.get('channels', {})
        require(isinstance(channels, dict), 'knowledge.channels: объект')
        self.channels = {}
        for cid, row in sorted(channels.items()):
            require(isinstance(cid, str) and cid and isinstance(row, dict) and set(row) <= {
                'projects', 'payer', 'cost', 'from_nodes', 'holder_source', 'to_nodes', 'holder_target',
                'range', 'chance',
            }, f'knowledge.channels.{cid}: неверные поля')
            plist = row.get('projects', [])
            payer = row.get('payer')
            cost = row.get('cost', {})
            fnodes = row.get('from_nodes')
            tnodes = row.get('to_nodes')
            hsrc = row.get('holder_source')
            htgt = row.get('holder_target')
            rng = row.get('range', 1)
            chance = row.get('chance', 0.3)
            require(isinstance(plist, list) and all(p in self.projects for p in plist) and len(set(plist)) == len(plist)
                    and (payer is None or payer in self.actors)
                    and isinstance(cost, dict) and all(isinstance(r, str) and integer(v, 1) for r, v in cost.items())
                    and (not cost or payer is not None)
                    and (fnodes is None or (isinstance(fnodes, list) and all(n in sim.nodes for n in fnodes)))
                    and (tnodes is None or (isinstance(tnodes, list) and all(n in sim.nodes for n in tnodes)))
                    and (hsrc is None or hsrc in self.actors) and (htgt is None or htgt in self.actors)
                    and integer(rng, 1) and type(chance) in (int, float) and 0 <= chance <= 1,
                    f'knowledge.channels.{cid}: неверные параметры')
            self.channels[cid] = {
                'projects': sorted(plist), 'payer': payer, 'cost': dict(sorted(cost.items())),
                'from_nodes': list(fnodes) if fnodes is not None else None, 'holder_source': hsrc,
                'to_nodes': list(tnodes) if tnodes is not None else None, 'holder_target': htgt,
                'range': rng, 'chance': float(chance),
            }

        esp = data.get('espionage')
        require(esp is None or (isinstance(esp, dict) and set(esp) <= {'chance', 'max_per_op'}
                                and type(esp.get('chance', 0.5)) in (int, float) and 0 <= esp.get('chance', 0.5) <= 1
                                and integer(esp.get('max_per_op', 1), 1)
                                and sim.covert is not None and sim.recon is not None),
                'knowledge.espionage: нужны модули covert и recon, chance 0..1, max_per_op >= 1')
        self.esp_cfg = ({'chance': float(esp.get('chance', 0.5)), 'max_per_op': esp.get('max_per_op', 1)}
                        if esp is not None else None)

        cap = data.get('capture')
        require(cap is None or (isinstance(cap, dict) and set(cap) <= {'keep_chance', 'origin_keeps'}
                                and type(cap.get('keep_chance', 0.8)) in (int, float) and 0 <= cap.get('keep_chance', 0.8) <= 1
                                and type(cap.get('origin_keeps', True)) is bool),
                'knowledge.capture: неверные параметры захвата')
        self.cap_cfg = ({'keep_chance': float(cap.get('keep_chance', 0.8)),
                         'origin_keeps': cap.get('origin_keeps', True)} if cap is not None else None)

        # Базовые значения для идемпотентного пересчёта производных характеристик
        self._base_troop_q = {k: t.quality for k, t in sim.units.troops.types.items()} if sim.units is not None else {}
        self._base_mob_profiles = ({k: p for k, p in sim.mobility.profiles.items()}
                                   if getattr(sim, 'mobility', None) is not None else {})
        self._base_source_rec = ({k: s.recovery for k, s in sim.resources.sources.items()}
                                 if sim.resources is not None else {})
        self._base_sensors = ({cid: (cfg['radius'], sim.recon.reliability[cid])
                               for cid, cfg in sim.recon.channels.items()}
                              if sim.recon is not None else {})

        self.known = {a: sorted(init_known.get(a, [])) for a in self.actors}
        self.progress = {p: 0 for p in self.projects}
        self.done = {p: False for p in self.projects}
        self.center_holders = {p: self._holder(cfg['node']) if cfg['node'] is not None else None
                               for p, cfg in self.projects.items()}
        self._apply_derived()

    def _holder(self, node):
        if node is None:
            return None
        if self.sim.units is not None:
            return self.sim.units.node_holder(node)
        return self.sim.map['places'][node].get('owner') if self.sim.map else None

    def _validate_result(self, pkey, owner, result):
        require(isinstance(result, dict) and set(result) <= {
            'unlock_effects', 'unlock_recipes', 'troop_quality', 'mobility_profile',
            'source_boost', 'sensor_boost',
        }, f'knowledge.{pkey}.result: неизвестные поля результата')
        eff = result.get('unlock_effects', [])
        rec = result.get('unlock_recipes', [])
        tq = result.get('troop_quality', {})
        mob = result.get('mobility_profile', {})
        sb = result.get('source_boost', {})
        sens = result.get('sensor_boost', {})
        sim = self.sim
        require(isinstance(eff, list) and all(isinstance(e, str) and sim.effects is not None and e in sim.effects.defs for e in eff)
                and isinstance(rec, list) and all(isinstance(r, str) and sim.recipes is not None and r in sim.recipes.recipes for r in rec)
                and isinstance(tq, dict) and all(sim.units is not None and k in sim.units.troops.types
                                                 and type(v) in (int, float) and v > 0 and round(v, 4) == v
                                                 for k, v in tq.items())
                and isinstance(mob, dict) and all(getattr(sim, 'mobility', None) is not None and k in sim.mobility.profiles
                                                  and v in ('ground', 'flight', 'naval') for k, v in mob.items())
                and isinstance(sb, dict) and all(sim.resources is not None and k in sim.resources.sources
                                                 and integer(v) for k, v in sb.items())
                and isinstance(sens, dict) and all(sim.recon is not None and cid in sim.recon.channels
                                                   and isinstance(cfg, dict) and set(cfg) <= {'radius_add', 'reliability_add'}
                                                   and integer(cfg.get('radius_add', 0)) and integer(cfg.get('reliability_add', 0))
                                                   for cid, cfg in sens.items()),
                f'knowledge.{pkey}.result: неверные параметры результата')

    def _clean_result(self, r):
        return {
            'unlock_effects': sorted(r.get('unlock_effects', [])),
            'unlock_recipes': sorted(r.get('unlock_recipes', [])),
            'troop_quality': {k: float(v) for k, v in sorted(r.get('troop_quality', {}).items())},
            'mobility_profile': dict(sorted(r.get('mobility_profile', {}).items())),
            'source_boost': {k: v for k, v in sorted(r.get('source_boost', {}).items())},
            'sensor_boost': {k: dict(v) for k, v in sorted(r.get('sensor_boost', {}).items())},
        }

    # --- Запросы открытия возможностей ---

    def effect_unlocked(self, actor, effect_id):
        if effect_id not in self.locked_effects:
            return True
        known = set(self.known.get(actor, ()))
        for pkey in known:
            if effect_id in self.projects[pkey]['result']['unlock_effects']:
                return True
        return False

    def recipe_unlocked(self, recipe_id):
        if recipe_id not in self.locked_recipes:
            return True
        rec = self.sim.recipes.recipes[recipe_id]
        node = rec['node']
        store_owner = self.sim.stores[rec['outputs'][0]['store']].owner
        holder = self._holder(node)
        for pkey, cfg in self.projects.items():
            if recipe_id not in cfg['result']['unlock_recipes']:
                continue
            if any(pkey in self.known.get(a, ()) for a in (store_owner, holder) if a is not None):
                return True
        return False

    def _any_known(self, pkey):
        return any(pkey in self.known.get(a, ()) for a in self.actors)

    def _apply_derived(self):
        sim = self.sim
        # Качество типов войск — берётся максимальный множитель среди доступных миру проектов
        if sim.units is not None and self._base_troop_q:
            types = dict(sim.units.troops.types)
            for kind, base_q in self._base_troop_q.items():
                mult = 1.0
                for pkey, cfg in self.projects.items():
                    m = cfg['result']['troop_quality'].get(kind)
                    if m is not None and self._any_known(pkey):
                        mult = max(mult, m)
                q = max(1, int(round(float(base_q) * mult)))
                if types[kind].quality != q:
                    types[kind] = replace(types[kind], quality=q)
            sim.units.troops.types = types
            for key, form in sorted(sim.units.forms.items()):
                if form.scale == 'ordinary' and form.troops:
                    new_c = sim.units.troops.combat(form.troops)
                    if new_c != form.combat:
                        sim.units.set_composition(key, replace(form, combat=new_c))

        if getattr(sim, 'mobility', None) is not None and self._base_mob_profiles:
            profiles = dict(sim.mobility.profiles)
            for pname, base_p in self._base_mob_profiles.items():
                loc = base_p.locomotion
                for pkey, cfg in self.projects.items():
                    new_loc = cfg['result']['mobility_profile'].get(pname)
                    if new_loc is not None and self._any_known(pkey):
                        loc = new_loc
                if profiles[pname].locomotion != loc:
                    profiles[pname] = replace(profiles[pname], locomotion=loc)
            sim.mobility.profiles = profiles

        if sim.resources is not None and self._base_source_rec:
            for skey, base_rec in self._base_source_rec.items():
                add = 0
                for pkey, cfg in self.projects.items():
                    if self._any_known(pkey):
                        add += cfg['result']['source_boost'].get(skey, 0)
                sim.resources.sources[skey].recovery = base_rec + add

        if sim.recon is not None and self._base_sensors:
            for cid, (base_r, base_rel) in self._base_sensors.items():
                r_add, rel_add = 0, 0
                for pkey, cfg in self.projects.items():
                    if self._any_known(pkey):
                        sb = cfg['result']['sensor_boost'].get(cid)
                        if sb:
                            r_add += sb.get('radius_add', 0)
                            rel_add += sb.get('reliability_add', 0)
                sim.recon.channels[cid]['radius'] = max(0, base_r + r_add)
                sim.recon.reliability[cid] = max(0, min(100, base_rel + rel_add))

    # --- Ход ---

    def begin_turn(self, turn, note):
        self._research_step(turn, note)
        self._capture_step(turn, note)
        self._diffusion_step(turn, note)
        self._espionage_step(turn, note)
        self._apply_derived()
        note('knowledge_state', 'knowledge', 'Снимок знаний и открытых возможностей на начало хода',
             turn=turn, snapshot=self._state_dict())

    def _requirements_met(self, pkey, cfg):
        node = cfg['node']
        if cfg['requires_tags']:
            if node is None:
                return False
            tags = set(self.site_tags.get(node, []))
            infra = getattr(self.sim, 'infrastructure', None)
            if infra is not None:
                tags.update(infra.node_tags.get(node, []))
            if any(t not in tags for t in cfg['requires_tags']):
                return False
        rskill = cfg['requires_skill']
        if rskill is not None:
            stock = self.sim.labor.skill_stock.get(node, {}).get(rskill['skill'], 0)
            if stock < rskill['min_workers']:
                return False
        return True

    def _research_step(self, turn, note):
        sim = self.sim
        for pkey, cfg in sorted(self.projects.items()):
            if self.done[pkey] or turn < cfg['starts']:
                continue
            if not self._requirements_met(pkey, cfg):
                note('knowledge_paused', pkey, 'Проект развития ожидает учреждений или кадров',
                     project=pkey, reason='requires', progress=self.progress[pkey], duration=cfg['duration'])
                continue
            cost = cfg['cost']
            payer = cfg['owner']
            pool = sim.council.resources[payer]
            retained = sim.council.retained.get(payer, {})
            if cost and any(pool.get(r, 0) - retained.get(r, 0) < amount for r, amount in cost.items()):
                note('knowledge_paused', pkey, 'Проект развития приостановлен из-за отсутствия ресурсов',
                     project=pkey, reason='cost', progress=self.progress[pkey], duration=cfg['duration'])
                continue
            for r, amount in cost.items():
                pool[r] -= amount
                sim.council.net_production[r] = sim.council.net_production.get(r, 0) - amount
            self.progress[pkey] += 1
            paid = dict(cost)
            note('knowledge_progress', pkey, 'Выполнен шаг проекта развития', project=pkey,
                 owner=payer, progress=self.progress[pkey], duration=cfg['duration'], paid=paid)
            if self.progress[pkey] >= cfg['duration']:
                self.done[pkey] = True
                if pkey not in self.known[payer]:
                    self.known[payer] = sorted(self.known[payer] + [pkey])
                note('knowledge_completed', pkey, 'Завершён проект развития и открыты возможности',
                     project=pkey, owner=payer, duration=cfg['duration'], result=cfg['result'])

    def _nodes_in_scope(self, explicit, holder_filter):
        if explicit is not None:
            return [n for n in explicit if holder_filter is None or self._holder(n) == holder_filter]
        if holder_filter is not None:
            return sorted(n for n in self.sim.nodes if self._holder(n) == holder_filter)
        return sorted(self.sim.nodes)

    def _within_range(self, sources, rng):
        adj = {n: set() for n in self.sim.nodes}
        for ekey, edge in self.sim.edges.items():
            if ekey in self.sim.closed:
                continue
            a, b = edge.nodes
            adj[a].add(b)
            adj[b].add(a)
        reachable = set()
        for src in sources:
            frontier = {src}
            seen = {src}
            for _ in range(rng):
                nxt = set()
                for cur in frontier:
                    for nb in adj.get(cur, ()):
                        if nb not in seen:
                            seen.add(nb)
                            nxt.add(nb)
                frontier = nxt
            reachable.update(seen - {src})
        return reachable

    def _diffusion_step(self, turn, note):
        seed = self.sim.scenario.get('seed', 0)
        for cid, ch in sorted(self.channels.items()):
            if ch['cost'] and not self._pay_pool_simple(ch['payer'], ch['cost']):
                note('knowledge_diffusion_paused', cid, 'Канал распространения знаний не оплачен', channel=cid)
                continue
            s_nodes = self._nodes_in_scope(ch['from_nodes'], ch['holder_source'])
            t_nodes = set(self._nodes_in_scope(ch['to_nodes'], ch['holder_target']))
            plist = ch['projects'] or sorted(self.projects)
            for pkey in plist:
                # Источники, чей держатель знает проект
                srcs = [s for s in s_nodes if pkey in self.known.get(self._holder(s), ())]
                if not srcs:
                    continue
                dsts = self._within_range(srcs, ch['range']) & t_nodes
                for t in sorted(dsts):
                    actor_b = self._holder(t)
                    if actor_b not in self.known or pkey in self.known[actor_b]:
                        continue
                    src_a = next((self._holder(s) for s in sorted(srcs) if self._holder(s) != actor_b), self._holder(sorted(srcs)[0]))
                    rng = random.Random(f'{seed}|know|{cid}|{pkey}|{t}|{turn}')
                    if rng.random() < ch['chance']:
                        self.known[actor_b] = sorted(self.known[actor_b] + [pkey])
                        note('knowledge_diffused', pkey, 'Знание распространилось через сценарный канал',
                             project=pkey, channel=cid, from_actor=src_a, to_actor=actor_b, node=t)
            self._apply_derived()

    def _pay_pool_simple(self, actor, cost):
        pool = self.sim.council.resources.get(actor)
        if pool is None:
            return False
        retained = self.sim.council.retained.get(actor, {})
        if any(pool.get(r, 0) - retained.get(r, 0) < amount for r, amount in cost.items()):
            return False
        for r, amount in cost.items():
            pool[r] -= amount
            self.sim.council.net_production[r] = self.sim.council.net_production.get(r, 0) - amount
        return True

    def _espionage_step(self, turn, note):
        if self.esp_cfg is None or not self.sim.journal:
            return
        seed = self.sim.scenario.get('seed', 0)
        serial = 0
        for e in self.sim.journal[-1]['entries']:
            if e['kind'] != 'covert_applied':
                continue
            spy_actor = e.get('actor')
            if spy_actor not in self.known:
                continue
            for res in e.get('results', []):
                if res.get('kind') != 'spy':
                    continue
                node = res.get('node')
                target_actor = self._holder(node)
                if target_actor not in self.known or target_actor == spy_actor:
                    continue
                candidates = [p for p in self.known[target_actor] if p not in self.known[spy_actor]][:self.esp_cfg['max_per_op']]
                for pkey in candidates:
                    serial += 1
                    rng = random.Random(f'{seed}|know-spy|{turn}|{serial}|{pkey}|{node}|{spy_actor}')
                    if rng.random() < self.esp_cfg['chance']:
                        self.known[spy_actor] = sorted(self.known[spy_actor] + [pkey])
                        note('knowledge_stolen', pkey, 'Шпионаж перенёс знание к другому актору',
                             project=pkey, from_actor=target_actor, to_actor=spy_actor, node=node)
        if serial:
            self._apply_derived()

    def _capture_step(self, turn, note):
        if self.cap_cfg is None:
            return
        seed = self.sim.scenario.get('seed', 0)
        changed = False
        for pkey, cfg in sorted(self.projects.items()):
            node = cfg['node']
            if node is None:
                continue
            now_holder = self._holder(node)
            prev_holder = self.center_holders.get(pkey)
            if now_holder == prev_holder:
                continue
            self.center_holders[pkey] = now_holder
            changed = True
            if now_holder not in self.known:
                continue
            known_by_prev = prev_holder in self.known and pkey in self.known[prev_holder]
            if not known_by_prev:
                continue
            already_knows = pkey in self.known[now_holder]
            rng = random.Random(f'{seed}|know-cap|{turn}|{pkey}|{node}|{prev_holder}|{now_holder}')
            transferred = (not already_knows) and rng.random() < self.cap_cfg['keep_chance']
            if transferred:
                self.known[now_holder] = sorted(self.known[now_holder] + [pkey])
            if not self.cap_cfg['origin_keeps'] and prev_holder in self.known:
                self.known[prev_holder] = [p for p in self.known[prev_holder] if p != pkey]
            note('knowledge_captured', pkey, 'Захват центра знаний перераспределил наработки',
                 project=pkey, node=node, from_actor=prev_holder, to_actor=now_holder,
                 transferred=transferred, already_knew=already_knows,
                 origin_keeps=self.cap_cfg['origin_keeps'])
        if changed:
            self._apply_derived()

    # --- Снимок и восстановление ---

    def _state_dict(self):
        return {
            'known': {a: sorted(self.known[a]) for a in sorted(self.known)},
            'progress': dict(sorted(self.progress.items())),
            'done': {p: self.done[p] for p in sorted(self.done)},
            'center_holders': dict(sorted(self.center_holders.items())),
        }

    def _set_state(self, state):
        self.known = {a: list(lst) for a, lst in state['known'].items()}
        self.progress = dict(state['progress'])
        self.done = dict(state['done'])
        self.center_holders = dict(state['center_holders'])
        self._apply_derived()

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {'known', 'progress', 'done', 'center_holders'},
                'Некорректный снимок knowledge')
        last = None
        for record in journal:
            rows = [e['snapshot'] for e in record['entries'] if e['kind'] == 'knowledge_state']
            require(len(rows) == 1, 'Должен быть один knowledge_state за завершённый ход')
            self._check_state(rows[0])
            last = rows[0]
            require(record['state'].get('knowledge') == last, 'Снимок knowledge в итоге хода расходится с knowledge_state')
        for e in planning:
            if e['kind'] == 'knowledge_state':
                self._check_state(e['snapshot'])
                last = e['snapshot']
        if last is None:
            last = self._state_dict()
        require(state == last, 'Корневой снимок knowledge расходится с журналом')
        self._set_state(last)
        # Восстанавливаем зависимые характеристики пула ресурсов/сенсоров и проверяем сходимость балансов выше
        self._apply_derived()

    def _check_state(self, s):
        require(set(s['known']) == set(self.actors) and set(s['progress']) == set(self.projects)
                and set(s['done']) == set(self.projects), 'Неверный состав ключей в knowledge_state')
        for a, lst in s['known'].items():
            require(all(p in self.projects for p in lst) and lst == sorted(set(lst)), 'Неверный список знаний актора')
        require(all(integer(v) for v in s['progress'].values())
                and all(0 <= s['progress'][p] <= self.projects[p]['duration'] for p in self.projects),
                'Неверный прогресс проекта в knowledge_state')

    def visible(self, actor):
        result = {}
        for pkey, cfg in sorted(self.projects.items()):
            if cfg['owner'] == actor or pkey in self.known.get(actor, ()):
                result[pkey] = {
                    'owner': cfg['owner'], 'progress': self.progress[pkey], 'duration': cfg['duration'],
                    'done': self.done[pkey], 'known': pkey in self.known.get(actor, ()),
                    'result': cfg['result'] if cfg['owner'] == actor or pkey in self.known.get(actor, ()) else {},
                }
        return result
