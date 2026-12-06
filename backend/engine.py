from copy import deepcopy
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from typing import Any

from pydantic import ValidationError

from .dsl import ActionIntent, IntField, WorldConfig, matches_field


@dataclass
class WorldState:
    location_id: str
    attributes: dict[str, int | str | bool]
    inventory: dict[str, int]
    shop_stocks: dict[str, dict[str, int]]
    npc_affinity: dict[str, int]
    virtual_hour: int
    seed: int
    rng_step: int = 0
    step_count: int = 0

    @classmethod
    def initial(cls, config: WorldConfig, seed: int):
        return cls(
            config.character_init.initial_location_id,
            {name: definition.init for name, definition in config.state_schema.items()},
            dict(config.character_init.initial_inventory),
            {shop.id: {item_id: item.stock for item_id, item in shop.inventory.items()} for shop in config.shops},
            {npc.id: npc.init_affinity for npc in config.npcs},
            (config.initial_time.day - 1) * 24 + config.initial_time.hour,
            seed,
        )

    def visible(self):
        return {
            'location_id': self.location_id,
            'attributes': self.attributes,
            'inventory': self.inventory,
            'shop_stocks': self.shop_stocks,
            'npc_affinity': self.npc_affinity,
            'virtual_day': self.virtual_hour // 24 + 1,
            'virtual_hour': self.virtual_hour % 24,
        }


@dataclass
class Check:
    rule: str
    passed: bool
    have: Any
    need: Any


@dataclass
class Result:
    action_id: str
    params: dict
    state: WorldState
    checks: list[Check]
    adjudication: str = 'REJECTED'
    outcome: str = 'NOT_EXECUTED'
    reason: str = ''
    diff: dict = field(default_factory=dict)
    dice: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    ending: dict | None = None
    milestone: bool = False


class WorldEngine:
    def __init__(self, config: WorldConfig):
        self.config = config
        self.locations = {entry.id: entry for entry in config.locations}
        self.items = {entry.id: entry for entry in config.items}
        self.shops = {entry.id: entry for entry in config.shops}
        self.jobs = {entry.id: entry for entry in config.jobs}
        self.npcs = {entry.id: entry for entry in config.npcs}
        self.actions = {entry.action_id: entry for entry in config.dynamic_actions}
        self.currency = config.world_meta.currency_field
        self.currency_bounds = config.state_schema[self.currency]

    def conditions(self, state, conditions):
        checks = []
        for condition in conditions:
            have = state.attributes[condition.field]
            need = condition.value
            if condition.op == '>=':
                passed = have >= need
            elif condition.op == '<=':
                passed = have <= need
            elif condition.op == 'in':
                passed = have in need
            else:
                passed = type(have) is type(need) and have == need
            checks.append(Check(f'{condition.field} {condition.op}', passed, have, need))
        return checks

    def checks(self, state, intent):
        action, params = intent.action_id, intent.params
        if action == 'move':
            target = params['target_location_id']
            neighbors = self.locations[state.location_id].connected_to
            return [
                Check('connected_location', target in neighbors, target, neighbors),
                self.minimum('vitality', state.attributes['vitality'], 10),
            ]
        if action == 'trade':
            return self.trade_checks(state, params)
        if action in ('work', 'social'):
            index, key = (self.jobs, 'job_id') if action == 'work' else (self.npcs, 'npc_id')
            entity = index.get(params[key])
            if entity is None:
                return [Check(key, False, params[key], 'known identifier')]
            checks = [self.at_location(state, entity.location_id)]
            if action == 'work':
                checks.append(self.minimum('vitality', state.attributes['vitality'], entity.vitality_cost))
            return checks
        if action in ('rest', 'observe'):
            return []
        rule = self.actions.get(action)
        if rule is None:
            return [Check('action_id', False, action, 'known action')]
        return [self.at_location(state, rule.location_id), *self.conditions(state, rule.conditions)]

    def trade_checks(self, state, params):
        shop = self.shops.get(params['shop_id'])
        item_id = params['item_id']
        if shop is None:
            return [Check('shop_id', False, params['shop_id'], 'known shop')]
        product = shop.inventory.get(item_id)
        checks = [self.at_location(state, shop.location_id)]
        if product is None:
            return [*checks, Check('shop_item', False, item_id, list(shop.inventory))]
        quantity = params['quantity']
        if params['direction'] == 'buy':
            return [
                *checks, self.minimum('shop_stock', state.shop_stocks[shop.id][item_id], quantity),
                self.minimum(self.currency, state.attributes[self.currency], self.currency_bounds.min + quantity * product.price),
            ]
        sellable = self.items[item_id].sellable
        return [
            *checks, Check('sellable', sellable, sellable, True),
            self.minimum('inventory', state.inventory.get(item_id, 0), quantity),
            self.minimum('currency_capacity', self.currency_bounds.max - state.attributes[self.currency],
                         quantity * (product.price // 2)),
        ]

    @staticmethod
    def minimum(rule, have, need):
        return Check(rule, have >= need, have, need)

    @staticmethod
    def at_location(state, location_id):
        return Check('location', location_id in (None, state.location_id), state.location_id, location_id)

    def adjust(self, state, key, delta):
        bounds = self.config.state_schema[key]
        if not isinstance(bounds, IntField) or type(delta) is not int:
            raise ValueError(f'invalid runtime delta: {key}')
        state.attributes[key] = max(bounds.min, min(bounds.max, state.attributes[key] + delta))

    def apply_effects(self, state, effects):
        for effect in effects:
            if effect.op == 'delta':
                self.adjust(state, effect.field, effect.value)
            else:
                if not matches_field(self.config.state_schema[effect.field], effect.value, bounded=True):
                    raise ValueError(f'invalid runtime set: {effect.field}')
                state.attributes[effect.field] = effect.value

    def roll(self, result, label, probability):
        state = result.state
        step = state.rng_step
        digest = sha256(f'{state.seed}:{step}'.encode('ascii')).digest()
        raw = int.from_bytes(digest[:8], 'big')
        value = min(raw / 2**64, float.fromhex('0x1.fffffffffffffp-1'))
        state.rng_step += 1
        passed = value < probability
        result.dice.append({'source': label, 'step': step, 'roll': value, 'probability': probability, 'passed': passed})
        return passed

    def execute(self, state, action_id, params, *, seen_events=(), wait_until=None):
        result = Result(action_id, params, state, [])
        try:
            intent = ActionIntent(action_id=action_id, params=params)
        except ValidationError as error:
            result.reason = 'invalid_action_parameters'
            result.checks = [Check('params', False, None, error.errors(include_input=False, include_url=False)[0]['msg'])]
            return result
        result.checks = self.checks(state, intent)
        failure = next((check for check in result.checks if not check.passed), None)
        if failure:
            result.reason = failure.rule
            return result

        result.state = deepcopy(state)
        result.adjudication = 'APPROVED'
        name = self.apply_action(result, intent)
        result.state.virtual_hour = max(state.virtual_hour, wait_until or 0) + 1
        result.state.step_count += 1
        self.apply_effects(result.state, self.config.tick_effects)
        self.resolve_events(result, seen_events)
        self.check_ending(result)
        result.reason = name
        after = result.state.visible()
        result.diff = {
            key: {'before': value, 'after': after[key]}
            for key, value in state.visible().items() if value != after[key]
        }
        return result

    def apply_action(self, result, intent):
        action, p, state = intent.action_id, intent.params, result.state
        result.outcome = 'SUCCESS'
        if action == 'move':
            self.adjust(state, 'vitality', -10)
            state.location_id = p['target_location_id']
            return f'前往{self.locations[state.location_id].name}'
        if action == 'trade':
            shop_id, item_id, quantity = p['shop_id'], p['item_id'], p['quantity']
            price = self.shops[shop_id].inventory[item_id].price
            buying = p['direction'] == 'buy'
            self.adjust(state, self.currency, -price * quantity if buying else (price // 2) * quantity)
            state.inventory[item_id] = state.inventory.get(item_id, 0) + (quantity if buying else -quantity)
            state.shop_stocks[shop_id][item_id] += -quantity if buying else quantity
            return f'{"买入" if buying else "卖出"}{quantity}件{self.items[item_id].name}'
        if action == 'work':
            job = self.jobs[p['job_id']]
            self.adjust(state, 'vitality', -job.vitality_cost)
            self.adjust(state, job.reward_field, job.reward_amount)
            return job.name
        if action == 'rest':
            self.adjust(state, 'vitality', 30)
            return '休息'
        if action == 'social':
            npc = self.npcs[p['npc_id']]
            state.npc_affinity[npc.id] = min(100, state.npc_affinity[npc.id] + 5)
            return f'和{npc.name}交谈'
        if action == 'observe':
            return self.locations[state.location_id].description
        rule = self.actions[action]
        passed = self.roll(result, action, rule.success_probability)
        result.outcome = 'SUCCESS' if passed else 'FAILURE'
        result.milestone = passed and rule.is_milestone
        self.apply_effects(state, rule.on_success if passed else rule.on_failure)
        return rule.name

    def resolve_events(self, result, seen_events):
        state = result.state
        for event in self.config.world_events:
            if (event.once and event.event_id in seen_events) or event.location_id not in (None, state.location_id):
                continue
            if event.trigger == 'on_enter_location' and result.action_id != 'move':
                continue
            checks = self.conditions(state, event.conditions)
            if not all(check.passed for check in checks) or not self.roll(result, event.event_id, event.probability):
                continue
            before = dict(state.attributes)
            self.apply_effects(state, event.effects)
            result.events.append({
                'event_id': event.event_id, 'name': event.name, 'ask_user': event.ask_user,
                'checks': [asdict(check) for check in checks],
                'effects': {key: {'before': value, 'after': state.attributes[key]}
                            for key, value in before.items() if value != state.attributes[key]},
            })
            result.milestone |= event.is_milestone
            break

    def check_ending(self, result):
        state = result.state
        for rule in sorted(self.config.ending_rules, key=lambda entry: entry.kind != 'failure'):
            if all(check.passed for check in self.conditions(state, rule.conditions)):
                result.ending = {'id': rule.ending_id, 'name': rule.name, 'kind': rule.kind}
                result.milestone = True
                return
        if state.step_count >= self.config.chapter_step_budget:
            result.ending = {'id': 'chapter_budget', 'name': '本章结束', 'kind': 'chapter'}
            result.milestone = True

    def inspect_actions(self, state):
        choices = []

        def add(action, name, params, **details):
            checks = self.checks(state, ActionIntent(action_id=action, params=params))
            choices.append({
                'action_id': action, 'name': name, 'params': params, **details,
                'available': all(check.passed for check in checks), 'checks': [asdict(check) for check in checks],
            })

        for target in self.config.locations:
            if target.id != state.location_id or target.id in self.locations[state.location_id].connected_to:
                add('move', f'前往{target.name}', {'target_location_id': target.id})
        for shop in self.config.shops:
            for item_id, offer in shop.inventory.items():
                buy_limit = state.shop_stocks[shop.id][item_id]
                sell_limit = state.inventory.get(item_id, 0)
                if offer.price:
                    balance = state.attributes[self.currency] - self.currency_bounds.min
                    buy_limit = min(buy_limit, balance // offer.price)
                if offer.price // 2:
                    capacity = self.currency_bounds.max - state.attributes[self.currency]
                    sell_limit = min(sell_limit, capacity // (offer.price // 2))
                for direction, limit in [('buy', buy_limit), ('sell', sell_limit)]:
                    add('trade', self.items[item_id].name, {
                        'shop_id': shop.id, 'item_id': item_id, 'quantity': 1, 'direction': direction,
                    }, max_quantity=min(limit, 1_000_000))
        for job in self.config.jobs:
            add('work', job.name, {'job_id': job.id})
        for npc in self.config.npcs:
            add('social', npc.name, {'npc_id': npc.id, 'topic': '聊聊这里的见闻'})
        for rule in self.config.dynamic_actions:
            add(rule.action_id, rule.name, {})
        add('rest', '休息', {})
        add('observe', '看看周围', {})
        return choices

    def list_available_actions(self, state):
        return [choice for choice in self.inspect_actions(state) if choice['available']]
