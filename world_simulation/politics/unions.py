"""Межгосударственные объединения, уставы, бюджеты, гарантии, миротворческие мандаты и посредничество (12.5)."""

from copy import deepcopy
import json

from world_simulation.core.model import integer, require

UNION_EVENTS = frozenset({
    'union_member', 'union_exit_schedule', 'union_res_new', 'union_vote', 'union_resolved',
    'union_mandate', 'union_guarantee', 'union_guarantee_trigger', 'union_mediation',
    'union_fund', 'union_dues',
})
RES_KINDS = ('admit', 'expel', 'guarantee', 'fund', 'peacekeeping', 'mediation', 'sanction_call')


class Unions:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'organizations', 'commands', 'action_map'}, 'unions: неизвестные поля блока')
        raw = data.get('organizations', {})
        require(isinstance(raw, dict) and raw and sim.council is not None, 'unions.organizations: непустой объект и actors')
        actors = set(sim.council.resources)
        self.orgs = {}
        for key, row in sorted(raw.items()):
            require(isinstance(key, str) and key and isinstance(row, dict) and set(row) <= {
                'members', 'charter', 'budget', 'treasury_actor', 'description',
            }, f'unions.{key}: неверные поля объединения')
            members = row.get('members')
            treasury = row.get('treasury_actor', members[0] if isinstance(members, list) and members else None)
            require(isinstance(members, list) and len(members) >= 2 and len(set(members)) == len(members)
                    and all(m in actors for m in members) and treasury in actors,
                    f'unions.{key}: участники из actors (>=2) и treasury_actor')
            ch = row.get('charter', {})
            require(isinstance(ch, dict) and set(ch) <= {
                'join', 'leave', 'notice_turns', 'voting', 'rules', 'mediation',
            }, f'unions.{key}.charter: неверные поля')
            join_rule = ch.get('join', 'vote')
            leave_rule = ch.get('leave', 'free')
            notice = ch.get('notice_turns', 2)
            rules = ch.get('rules', list(RES_KINDS))
            require(join_rule in ('open', 'vote', 'closed') and leave_rule in ('free', 'notice', 'closed')
                    and integer(notice, 1) and isinstance(rules, list) and all(r in RES_KINDS for r in rules),
                    f'unions.{key}.charter: неверные правила вступления/выхода/компетенции')
            vot = ch.get('voting', {})
            require(isinstance(vot, dict) and set(vot) <= {
                'by', 'weights', 'quorum', 'threshold', 'veto_members',
            }, f'unions.{key}.charter.voting: неверные поля')
            by = vot.get('by', 'seats')
            weights = vot.get('weights', {})
            quorum = vot.get('quorum', 1)
            thresh = vot.get('threshold', 0.5)
            veto_m = vot.get('veto_members', [])
            require(by in ('seats', 'weights', 'institutions')
                    and isinstance(weights, dict) and all(k in actors and type(v) in (int, float) and v > 0 for k, v in weights.items())
                    and type(quorum) in (int, float) and quorum > 0
                    and ((type(thresh) is int and thresh >= 1) or (type(thresh) in (int, float) and 0 < thresh < 1))
                    and isinstance(veto_m, list) and all(m in actors for m in veto_m),
                    f'unions.{key}.charter.voting: неверные параметры весов/кворума/порога/вето')
            med = ch.get('mediation', {})
            require(isinstance(med, dict) and set(med) <= {'enabled'}, f'unions.{key}.mediation: неверные поля')
            budget = row.get('budget', {})
            require(isinstance(budget, dict) and set(budget) <= {'resource', 'amount', 'interval', 'starts'},
                    f'unions.{key}.budget: неверные поля')
            bres = budget.get('resource')
            bamt = budget.get('amount', 0)
            bint = budget.get('interval', 1)
            bstart = budget.get('starts', 1)
            require((bres is None or (isinstance(bres, str) and bres)) and integer(bamt)
                    and (bamt == 0 or (bres is not None and bres in sim.council.resources[treasury]
                                       and all(bres in sim.council.resources[m] for m in members)))
                    and integer(bint, 1) and integer(bstart, 1),
                    f'unions.{key}.budget: ресурс должен быть в пулах участников и казны объединения')
            self.orgs[key] = {
                'members_init': sorted(members), 'treasury_actor': treasury,
                'join': join_rule, 'leave': leave_rule, 'notice_turns': notice,
                'voting': {'by': by, 'weights': dict(weights), 'quorum': quorum,
                           'threshold': thresh, 'veto_members': sorted(set(veto_m))},
                'rules': sorted(set(rules)), 'mediation_enabled': med.get('enabled', True),
                'budget': {'resource': bres, 'amount': bamt, 'interval': bint, 'starts': bstart},
            }
        self.commands = data.get('commands', [])
        require(isinstance(self.commands, list), 'unions.commands: список')
        self.action_map = data.get('action_map', {})
        require(isinstance(self.action_map, dict) and all(isinstance(v, dict) for v in self.action_map.values()),
                'unions.action_map: объект')
        self._reset_state()

    def _reset_state(self):
        self.serial = 0
        self.members = {k: list(v['members_init']) for k, v in self.orgs.items()}
        self.resolutions = {}
        self.exits = {k: {} for k in self.orgs}
        self.mandates = {}
        self.guarantees = {}
        self.mediations = {}
        self.funds_spent = {k: 0 for k in self.orgs}
        self.dues_paid = {k: 0 for k in self.orgs}

    # --- События ---

    def _emit(self, event_kind, subject, text, **fields):
        self.sim.note(event_kind, subject, text, **fields)
        self._apply_event({'kind': event_kind, 'subject': subject, 'text': text, **fields})

    def _apply_event(self, e):
        kind = e['kind']
        if kind == 'union_member':
            lst = self.members.setdefault(e['org'], [])
            self.exits.get(e['org'], {}).pop(e['member'], None)
            if e['member_in']:
                if e['member'] not in lst:
                    self.members[e['org']] = sorted(lst + [e['member']])
                self.exits.get(e['org'], {}).pop(e['member'], None)
            elif e['member'] in lst:
                self.members[e['org']] = [m for m in lst if m != e['member']]
        elif kind == 'union_exit_schedule':
            self.exits.setdefault(e['org'], {})[e['member']] = e['due_turn']
        elif kind == 'union_res_new':
            row = {k: deepcopy(e[k]) for k in ('uid', 'org', 'proposer', 'params', 'ref', 'created_turn')}
            row['kind'] = e['res_kind']
            row.update(status='open', votes={}, outcome=None, yes=0.0, cast=0.0)
            self.resolutions[row['uid']] = row
            self.serial = max(self.serial, e['serial'])
        elif kind == 'union_vote':
            row = self.resolutions.get(e['uid'])
            if row is not None and row['status'] == 'open' and e['member'] in self.members.get(row['org'], []):
                row['votes'][e['member']] = e['choice']
        elif kind == 'union_resolved':
            row = self.resolutions.get(e['uid'])
            if row is not None and row['status'] == 'open':
                row['status'] = 'closed'
                row['outcome'] = e['outcome']
                row['yes'] = e['yes']
                row['cast'] = e['cast']
        elif kind == 'union_mandate':
            self.mandates[e['uid']] = {'uid': e['uid'], 'org': e['org'], 'kind': e['mandate_kind'], 'war': e['war'], 'until': e['until'], 'strength': e['strength']}
        elif kind == 'union_guarantee':
            self.guarantees[e['uid']] = {'uid': e['uid'], 'org': e['org'], 'protected': e['protected'],
                                         'guarantors': list(e['guarantors']), 'triggered_wars': []}
        elif kind == 'union_guarantee_trigger':
            g = self.guarantees.get(e['gid'])
            if g is not None and e['war'] not in g['triggered_wars']:
                g['triggered_wars'].append(e['war'])
        elif kind == 'union_mediation':
            self.mediations[e['uid']] = e['talk_id']
        elif kind == 'union_fund':
            self.funds_spent[e['org']] = self.funds_spent.get(e['org'], 0) + e['amount']
        elif kind == 'union_dues':
            self.dues_paid[e['org']] = self.dues_paid.get(e['org'], 0) + e['total_paid']

    # --- Веса голосов и правила устава ---

    def vote_weight(self, org, actor):
        v = self.orgs[org]['voting']
        if v['by'] == 'seats':
            return 1.0
        if v['by'] == 'weights':
            return float(v['weights'].get(actor, 1.0))
        inst = getattr(self.sim, 'institutions', None)
        if inst is not None and actor in inst.state:
            pol = inst.state[actor]
            return float(max(1, sum(len(holders) for holders in pol['organs'].values())))
        return float(v['weights'].get(actor, 1.0))

    def join_org(self, org, member):
        cfg = self.orgs.get(org)
        if cfg is None or member not in self.sim.council.resources or member in self.members.get(org, []):
            return False, 'already_or_unknown'
        if cfg['join'] != 'open':
            self.sim.note('union_refused', org, 'Вступление ограничено уставом организации (нужен голос или закрыто)',
                          org=org, member=member, reason='join_rule')
            return False, 'join_rule'
        self._emit('union_member', org, 'Участник вступил в объединение по открытому правилу',
                   org=org, member=member, member_in=True)
        return True, None

    def leave_org(self, org, member):
        cfg = self.orgs.get(org)
        if cfg is None or member not in self.members.get(org, []):
            return False, 'not_member'
        rule = cfg['leave']
        if rule == 'closed':
            self.sim.note('union_refused', org, 'Выход из объединения запрещён уставом', org=org, member=member, reason='leave_rule')
            return False, 'leave_rule'
        if rule == 'notice':
            due = self.sim.turn + cfg['notice_turns']
            self._emit('union_exit_schedule', org, 'Запланирован выход из объединения по уведомлению',
                       org=org, member=member, due_turn=due)
        else:
            self._emit('union_member', org, 'Участник покинул объединение', org=org, member=member, member_in=False)
        return True, None

    def propose_resolution(self, org, proposer, kind, params, ref=None):
        cfg = self.orgs.get(org)
        if cfg is None or kind not in cfg['rules'] or proposer not in self.members.get(org, []):
            self.sim.note('union_refused', org, 'Постановление вне компетенции устава или предложитель не участник',
                          org=org, reason='competence', res_kind=kind)
            return None, 'competence'
        if not isinstance(params, dict):
            return None, 'params'
        new_serial = self.serial + 1
        uid = f'{org}#r{new_serial}'
        self._emit('union_res_new', uid, 'Вынесена резолюция объединения на голосование',
                   uid=uid, org=org, res_kind=kind, proposer=proposer, params=deepcopy(params), ref=ref,
                   created_turn=self.sim.turn, serial=new_serial)
        return uid, None

    def _find_res(self, uid_or_ref):
        if uid_or_ref in self.resolutions:
            return self.resolutions[uid_or_ref]
        for row in self.resolutions.values():
            if row['ref'] is not None and row['ref'] == uid_or_ref:
                return row
        return None

    def vote_resolution(self, uid_or_ref, member, choice):
        row = self._find_res(uid_or_ref)
        if row is None or row['status'] != 'open' or member not in self.members.get(row['org'], []) or choice not in ('yes', 'no', 'abstain'):
            return False
        self._emit('union_vote', row['uid'], 'Голос участника по резолюции объединения',
                   uid=row['uid'], member=member, choice=choice)
        return True

    def resolve_resolution(self, uid_or_ref):
        row = self._find_res(uid_or_ref)
        if row is None or row['status'] != 'open':
            return False
        org = row['org']
        vcfg = self.orgs[org]['voting']
        cast = sum(self.vote_weight(org, m) for m in row['votes'] if row['votes'][m] in ('yes', 'no'))
        yes = sum(self.vote_weight(org, m) for m in row['votes'] if row['votes'][m] == 'yes')
        thresh = vcfg['threshold']
        quorum_ok = cast >= vcfg['quorum']
        if type(thresh) is int:
            th_ok = yes >= thresh
        else:
            th_ok = yes >= thresh * cast - 1e-9
        veto_hit = any(m in vcfg['veto_members'] and row['votes'].get(m) == 'no' for m in vcfg['veto_members'])
        passed = quorum_ok and th_ok and not veto_hit
        outcome = 'passed' if passed else ('vetoed' if veto_hit else 'failed')
        self._emit('union_resolved', row['uid'], 'Итог голосования по резолюции объединения',
                   uid=row['uid'], outcome=outcome, yes=round(yes, 4), cast=round(cast, 4))
        if passed:
            self._exec_resolution(row, yes_voters={m for m, c in row['votes'].items() if c == 'yes'})
        return passed

    # --- Исполнение постановлений (внешние эффекты только в живом ходе, состояние через события) ---

    def _transfer_pool(self, actor_from, actor_to, resource, amount):
        council = self.sim.council
        pool_f = council.resources[actor_from]
        pool_t = council.resources[actor_to]
        if amount <= 0 or pool_f.get(resource, 0) < amount or resource not in pool_t:
            return False
        pool_f[resource] -= amount
        pool_t[resource] += amount
        return True

    def _exec_resolution(self, row, yes_voters):
        org, kind, params = row['org'], row['kind'], row['params']
        cfg = self.orgs[org]
        if kind == 'admit':
            member = params.get('member')
            if member in self.sim.council.resources and member not in self.members[org]:
                self._emit('union_member', org, 'Объединение приняло нового участника голосованием',
                           org=org, member=member, member_in=True)
        elif kind == 'expel':
            member = params.get('member')
            if member in self.members[org]:
                self._emit('union_member', org, 'Объединение исключило участника постановлением',
                           org=org, member=member, member_in=False)
        elif kind == 'fund':
            res = params.get('resource', cfg['budget']['resource'])
            amount = params.get('amount', 0)
            recipient = params.get('recipient')
            treasury = cfg['treasury_actor']
            if (isinstance(res, str) and integer(amount, 1) and recipient in self.sim.council.resources
                    and self._transfer_pool(treasury, recipient, res, amount)):
                self._emit('union_fund', org, 'Средства общего фонда направлены получателю',
                           org=org, amount=amount, resource=res, recipient=recipient, treasury=treasury)
            else:
                self.sim.note('union_exec_failed', org, 'Выполнение постановления о фонде невозможно: нехватка средств или реквизиты',
                              org=org, reason='funds', res_kind=kind)
        elif kind == 'peacekeeping':
            war = params.get('war')
            duration = params.get('duration', 3)
            strength = params.get('strength', 1)
            if isinstance(war, str) and war in self.sim.wars.rules and integer(duration, 1) and integer(strength, 1):
                until = self.sim.turn + duration - 1
                self._emit('union_mandate', org, 'Утверждён миротворческий/наблюдательный мандат объединения',
                           uid=row['uid'], org=org, mandate_kind='peacekeeping', war=war, until=until, strength=strength)
        elif kind == 'guarantee':
            protected = params.get('protected')
            if protected in self.sim.council.resources:
                guarantors = sorted(m for m in self.members[org] if m != protected)
                self._emit('union_guarantee', org, 'Участники дали коллективную гарантию стороне',
                           uid=row['uid'], org=org, protected=protected, guarantors=guarantors)
        elif kind == 'mediation':
            dip = getattr(self.sim, 'diplomacy', None)
            template = params.get('template')
            parties = params.get('parties')
            proposer = params.get('proposer')
            tparams = params.get('params', {})
            if dip is None or not cfg['mediation_enabled'] or proposer not in self.sim.council.resources:
                self.sim.note('union_exec_failed', org, 'Посредничество невозможно: нет дипломатического модуля или мандата',
                              org=org, reason='mediation_unavailable')
                return
            talk_id, reason = dip.propose(template, proposer, parties, tparams, origin='mediation')
            if talk_id is None:
                self.sim.note('union_exec_failed', org, 'Посреднический вариант договора отклонён правилами шаблона',
                              org=org, reason=reason)
                return
            # Стороны, голосовавшие «за» посредничество, сразу подтверждают согласие; остальные вправе подписать позже
            consenting = params.get('consenting')
            signers = [p for p in parties if (p in yes_voters if consenting is None else p in consenting)]
            for signer in sorted(set(signers)):
                dip._force_sign_now(talk_id, signer)
            self._emit('union_mediation', row['uid'], 'Посредник объединения внёс согласованный вариант договора',
                       uid=row['uid'], talk_id=talk_id)
        elif kind == 'sanction_call':
            dip = getattr(self.sim, 'diplomacy', None)
            if dip is not None:
                by_actor = params.get('by_actor') or (sorted(yes_voters)[0] if yes_voters else None)
                if by_actor is not None:
                    dip.impose_sanction(by_actor, params.get('target'), params.get('kind', 'trade_ban_all'),
                                       params.get('goods'), params.get('rate', 0.0), params.get('duration'))

    # --- Ход, взносы и срабатывание гарантий ---

    def protections(self, turn):
        result = {}
        for uid, m in sorted(self.mandates.items()):
            if m['kind'] == 'peacekeeping' and turn <= m['until'] and m['war'] in self.sim.wars.rules:
                result.setdefault(m['war'], {})[uid] = ('truce', m['until'])
        return result

    def begin_turn(self, turn, note):
        # Выходы по истечении срока уведомления
        for org in sorted(self.orgs):
            for member, due in sorted(list(self.exits[org].items())):
                if turn >= due:
                    self._emit('union_member', org, 'Участник вышел после срока уведомления',
                               org=org, member=member, member_in=False)
        # Взносы бюджета
        for org, cfg in sorted(self.orgs.items()):
            b = cfg['budget']
            res, amount = b['resource'], b['amount']
            if not res or amount <= 0 or turn < b['starts'] or (turn - b['starts']) % b['interval'] != 0:
                continue
            treasury = cfg['treasury_actor']
            paid_by, missed_by = {}, {}
            total_paid = 0
            for member in list(self.members[org]):
                if member == treasury:
                    continue
                pool = self.sim.council.resources[member]
                retained = self.sim.council.retained.get(member, {})
                avail = max(0, pool.get(res, 0) - retained.get(res, 0))
                pay = min(amount, avail)
                if pay > 0:
                    if self._transfer_pool(member, treasury, res, pay):
                        paid_by[member] = pay
                        total_paid += pay
                if pay < amount:
                    missed_by[member] = amount - pay
            self._emit('union_dues', org, 'Сбор уставных взносов участников в бюджет объединения',
                       org=org, resource=res, paid_by=paid_by, missed_by=missed_by, total_paid=total_paid)

        # Срабатывание коллективных гарантий при войне против защищаемого участника
        if self.sim.wars.enabled:
            dip = getattr(self.sim, 'diplomacy', None)
            for gid, g in sorted(self.guarantees.items()):
                for wkey, wstate in sorted(self.sim.wars.states.items()):
                    if wstate.status != 'war' or wkey in g['triggered_wars']:
                        continue
                    parties = self.sim.wars.rules[wkey].parties
                    if g['protected'] not in parties:
                        continue
                    aggressors = [p for p in parties if p != g['protected']]
                    if not aggressors:
                        continue
                    self._emit('union_guarantee_trigger', g['protected'], 'Сработала коллективная гарантия объединения',
                               gid=gid, org=g['org'], war=wkey, target=g['protected'], aggressors=aggressors)
                    if dip is not None:
                        for guar in g['guarantors']:
                            for agg in aggressors:
                                dip.register_guarantee_trigger(guar, g['protected'], agg, g['org'])

        # Исполнение сценарных команд устава/голосования
        for cmd in self.commands:
            if cmd.get('turn') == turn:
                self.run_command(cmd)

    def run_command(self, cmd):
        op = cmd.get('op')
        org = cmd.get('org')
        if op == 'join':
            self.join_org(org, cmd['member'])
        elif op == 'leave':
            self.leave_org(org, cmd['member'])
        elif op == 'propose_res':
            self.propose_resolution(org, cmd['proposer'], cmd['kind'], cmd.get('params', {}), cmd.get('ref'))
        elif op == 'vote':
            self.vote_resolution(cmd.get('ref') or cmd.get('uid'), cmd['member'], cmd['choice'])
        elif op == 'resolve':
            self.resolve_resolution(cmd.get('ref') or cmd['uid'])

    def apply_action(self, actor, action):
        cmd = dict(self.action_map.get(action.id, {}))
        if not cmd:
            self.sim.note('union_refused', actor, 'Нет команды action_map для действия объединения', reason='no_action_map')
            return False
        cmd.setdefault('turn', self.sim.turn)
        cmd.setdefault('proposer', actor)
        before = json.dumps(self._state_dict(), sort_keys=True)
        self.run_command(cmd)
        after = json.dumps(self._state_dict(), sort_keys=True)
        refused = any(e['kind'] == 'union_refused' for e in self.sim.current[-2:])
        return not (refused and before == after)

    # --- Снимок, восстановление, видимость ---

    def _state_dict(self):
        return {
            'serial': self.serial,
            'members': {k: sorted(v) for k, v in self.members.items()},
            'resolutions': deepcopy(self.resolutions),
            'exits': {k: dict(sorted(v.items())) for k, v in self.exits.items()},
            'mandates': deepcopy(self.mandates),
            'guarantees': deepcopy(self.guarantees),
            'mediations': dict(sorted(self.mediations.items())),
            'funds_spent': dict(sorted(self.funds_spent.items())),
            'dues_paid': dict(sorted(self.dues_paid.items())),
        }

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and 'resolutions' in state, 'Некорректный снимок unions')
        self._reset_state()
        for entries in [r['entries'] for r in journal] + [planning]:
            for e in entries:
                if e['kind'] in UNION_EVENTS:
                    self._validate_entry(e)
                    self._apply_event(e)
        require(state == self._state_dict(), 'Состояние unions не совпадает с журнальными событиями')

    def _validate_entry(self, e):
        kind = e['kind']
        if kind in ('union_member', 'union_exit_schedule'):
            require(e.get('org') in self.orgs, 'Неизвестное объединение в событии union_member')
        elif kind in ('union_res_new', 'union_vote', 'union_resolved'):
            require(isinstance(e.get('uid'), str), 'Неверный ключ резолюции в событии unions')
        elif kind == 'union_guarantee_trigger':
            require(isinstance(e.get('gid'), str) and isinstance(e.get('war'), str), 'Неверное событие гарантии')

    def visible(self, actor):
        result = {}
        for org, cfg in sorted(self.orgs.items()):
            if actor not in self.members[org] and actor != cfg['treasury_actor']:
                continue
            open_res = {}
            for uid, row in sorted(self.resolutions.items()):
                if row['org'] != org or row['status'] != 'open':
                    continue
                open_res[uid] = {'kind': row['kind'], 'proposer': row['proposer'], 'params': deepcopy(row['params']),
                                 'votes_count': len(row['votes']), 'my_vote': row['votes'].get(actor)}
            result[org] = {
                'members': list(self.members[org]), 'open_resolutions': open_res,
                'treasury_actor': cfg['treasury_actor'],
                'funds_spent': self.funds_spent.get(org, 0), 'dues_paid': self.dues_paid.get(org, 0),
                'mandates': {uid: deepcopy(m) for uid, m in self.mandates.items() if m['org'] == org},
            }
        return result
