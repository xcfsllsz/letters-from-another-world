import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Id = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{0,63}$')]
Name = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Narrative = Annotated[str, StringConstraints(min_length=1, max_length=2_000)]
Number = Annotated[int, Field(ge=-1_000_000, le=1_000_000)]
Amount = Annotated[int, Field(ge=0, le=1_000_000)]
Quantity = Annotated[int, Field(ge=1, le=1_000_000)]
Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Scalar = Number | Name | bool


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class IntField(StrictModel):
    type: Literal['int']
    min: Number
    max: Number
    init: Number

    @model_validator(mode='after')
    def check_bounds(self):
        if not self.min <= self.init <= self.max:
            raise ValueError('int field requires min <= init <= max')
        return self


class EnumField(StrictModel):
    type: Literal['enum']
    values: Annotated[list[Name], Field(min_length=1, max_length=32)]
    init: Name

    @model_validator(mode='after')
    def check_values(self):
        if len(set(self.values)) != len(self.values) or self.init not in self.values:
            raise ValueError('enum values must be unique and contain init')
        return self


class BoolField(StrictModel):
    type: Literal['bool']
    init: bool


StateField = Annotated[IntField | EnumField | BoolField, Field(discriminator='type')]


class Condition(StrictModel):
    field: Id
    op: Literal['>=', '<=', '==', 'in']
    value: Scalar | Annotated[list[Scalar], Field(min_length=1, max_length=32)]


class Effect(StrictModel):
    field: Id
    op: Literal['delta', 'set']
    value: Scalar


Conditions = Annotated[list[Condition], Field(max_length=8)]
Effects = Annotated[list[Effect], Field(max_length=8)]


class DynamicAction(StrictModel):
    action_id: Id
    name: Name
    location_id: Id | None
    conditions: Conditions
    success_probability: Probability
    on_success: Effects
    on_failure: Effects
    is_milestone: bool


class WorldEvent(StrictModel):
    event_id: Id
    name: Name
    trigger: Literal['on_enter_location', 'on_tick']
    location_id: Id | None
    conditions: Conditions
    probability: Probability
    once: bool
    effects: Effects
    is_milestone: bool
    ask_user: bool


class EndingRule(StrictModel):
    ending_id: Id
    name: Name
    kind: Literal['success', 'failure']
    conditions: Annotated[list[Condition], Field(min_length=1, max_length=8)]


class WorldMeta(StrictModel):
    name: Name
    theme: Id
    world_summary: Narrative
    currency_field: Id
    currency_name: Name
    vitality_name: Name


class CharacterInit(StrictModel):
    name: Name
    identity: Narrative
    backstory: Narrative
    persona: Narrative
    goal: Narrative
    relationship_to_user: Narrative
    appearance_anchor: Narrative
    use_official_kanshan_assets: bool
    initial_location_id: Id
    initial_inventory: Annotated[dict[Id, Amount], Field(max_length=32)]


class InitialTime(StrictModel):
    day: Annotated[int, Field(ge=1, le=1_000_000)] = 1
    hour: Annotated[int, Field(ge=0, le=23)] = 8


class Location(StrictModel):
    id: Id
    name: Name
    description: Narrative
    connected_to: Annotated[list[Id], Field(max_length=16)]


class Item(StrictModel):
    id: Id
    name: Name
    base_price: Amount
    sellable: bool


class ShopItem(StrictModel):
    price: Amount
    stock: Amount


class Shop(StrictModel):
    id: Id
    location_id: Id
    inventory: Annotated[dict[Id, ShopItem], Field(max_length=32)]


class Job(StrictModel):
    id: Id
    name: Name
    location_id: Id
    vitality_cost: Annotated[int, Field(ge=0, le=100)]
    reward_field: Id
    reward_amount: Amount


class NPC(StrictModel):
    id: Id
    name: Name
    role: Narrative
    location_id: Id
    init_affinity: Annotated[int, Field(ge=-100, le=100)]


class MoveParams(StrictModel):
    target_location_id: Id


class TradeParams(StrictModel):
    shop_id: Id
    item_id: Id
    quantity: Quantity
    direction: Literal['buy', 'sell']


class WorkParams(StrictModel):
    job_id: Id


class SocialParams(StrictModel):
    npc_id: Id
    topic: Annotated[str, StringConstraints(min_length=1, max_length=240)]


ACTION_PARAMS = {
    'move': MoveParams, 'trade': TradeParams, 'work': WorkParams,
    'rest': StrictModel, 'social': SocialParams, 'observe': StrictModel,
}
RESERVED_ACTIONS = ACTION_PARAMS.keys() | {'boundary_guard', 'time_skip', 'chapter_continue'}
SYSTEM_FIELDS = {
    'session_id', 'user_id', 'state_version', 'active_execution_id', 'lease_until',
    'rng', 'rng_seed', 'rng_step', 'rng_algorithm', 'inventory', 'shop_stocks',
    'npc_affinity', 'location', 'location_id', 'clock', 'virtual_day', 'virtual_hour',
    'chapter_index', 'step_count', 'total_steps', 'step_budget', 'pending_decision',
    'lifecycle', 'next_tick_at', 'time_scale_seconds', 'ending_json', 'permissions',
    'pet_status', 'world_config_json', 'dynamic_state_json', 'inventory_json',
    'shop_stocks_json', 'npc_affinity_json', 'created_at', 'updated_at',
}


class ActionIntent(StrictModel):
    action_id: Id
    params: dict[str, object]

    @model_validator(mode='after')
    def check_params(self):
        ACTION_PARAMS.get(self.action_id, StrictModel).model_validate(self.params)
        return self


def unique_ids(entries, attr):
    ids = {getattr(entry, attr) for entry in entries}
    if len(ids) != len(entries):
        raise ValueError(f'duplicate {attr}')
    return ids


def matches_field(field, value, *, bounded=False):
    if isinstance(field, IntField):
        return type(value) is int and (not bounded or field.min <= value <= field.max)
    if isinstance(field, EnumField):
        return isinstance(value, str) and value in field.values
    return type(value) is bool


class WorldConfig(StrictModel):
    schema_version: Literal['1.1']
    world_meta: WorldMeta
    character_init: CharacterInit
    initial_time: InitialTime = Field(default_factory=InitialTime)
    state_schema: Annotated[dict[Id, StateField], Field(min_length=3, max_length=32)]
    locations: Annotated[list[Location], Field(min_length=1, max_length=16)]
    items: Annotated[list[Item], Field(max_length=32)]
    shops: Annotated[list[Shop], Field(max_length=16)]
    jobs: Annotated[list[Job], Field(max_length=16)]
    npcs: Annotated[list[NPC], Field(max_length=16)]
    dynamic_actions: Annotated[list[DynamicAction], Field(max_length=32)]
    world_events: Annotated[list[WorldEvent], Field(max_length=16)] = Field(default_factory=list)
    tick_effects: Effects = Field(default_factory=list)
    ending_rules: Annotated[list[EndingRule], Field(max_length=8)]
    chapter_step_budget: Annotated[int, Field(ge=1, le=20)] = 20

    @model_validator(mode='after')
    def check_world(self):
        if len(self.model_dump_json().encode()) > 65_536:
            raise ValueError('world configuration exceeds 64 KiB')
        self.check_entities()
        self.check_rules()
        return self

    def check_entities(self):
        if self.state_schema.keys() & SYSTEM_FIELDS:
            raise ValueError('state field uses a reserved identifier')
        vitality = self.state_schema.get('vitality')
        currency = self.state_schema.get(self.world_meta.currency_field)
        if not isinstance(vitality, IntField) or (vitality.min, vitality.max) != (0, 100):
            raise ValueError('vitality must be an int from 0 to 100')
        if not isinstance(currency, IntField) or currency.min < 0 or self.world_meta.currency_field == 'vitality':
            raise ValueError('currency must be a separate nonnegative int')
        if not isinstance(self.state_schema.get('stage'), EnumField):
            raise ValueError('stage must be an enum')

        location_ids = unique_ids(self.locations, 'id')
        item_ids = unique_ids(self.items, 'id')
        start = self.character_init.initial_location_id
        if start not in location_ids or not self.character_init.initial_inventory.keys() <= item_ids:
            raise ValueError('unknown initial location or inventory item')
        edges = {location.id: set(location.connected_to) for location in self.locations}
        if any(not targets <= location_ids for targets in edges.values()):
            raise ValueError('an edge references an unknown location')
        visited, remaining = set(), {start}
        while remaining:
            location = remaining.pop()
            visited.add(location)
            remaining.update(edges[location] - visited)
        if visited != location_ids:
            raise ValueError('a location cannot be reached from the initial location')

        for group in (self.shops, self.jobs, self.npcs):
            unique_ids(group, 'id')
            if any(entity.location_id not in location_ids for entity in group):
                raise ValueError('entity references an unknown location')
        if any(not shop.inventory.keys() <= item_ids for shop in self.shops):
            raise ValueError('shop references an unknown item')
        for job in self.jobs:
            if job.reward_field == 'vitality' or not isinstance(self.state_schema.get(job.reward_field), IntField):
                raise ValueError('job reward must reference an int resource other than vitality')

    def check_rules(self):
        location_ids = {location.id for location in self.locations}
        if unique_ids(self.dynamic_actions, 'action_id') & RESERVED_ACTIONS:
            raise ValueError('dynamic action uses a reserved identifier')
        unique_ids(self.world_events, 'event_id')
        unique_ids(self.ending_rules, 'ending_id')
        for rule in [*self.dynamic_actions, *self.world_events]:
            if rule.location_id is not None and rule.location_id not in location_ids:
                raise ValueError('rule references an unknown location')
        for rule in [*self.dynamic_actions, *self.world_events, *self.ending_rules]:
            for condition in rule.conditions:
                self.check_condition(condition)
        for action in self.dynamic_actions:
            self.check_effects(action.on_success, action.conditions)
            self.check_effects(action.on_failure, action.conditions)
        for event in self.world_events:
            self.check_effects(event.effects)
        self.check_effects(self.tick_effects)
        if any(effect.op != 'delta' or effect.value > 0 for effect in self.tick_effects):
            raise ValueError('tick_effects must be nonpositive integer deltas')

    def check_condition(self, condition):
        field = self.state_schema.get(condition.field)
        if field is None:
            raise ValueError(f'unknown condition field: {condition.field}')
        if condition.op in ('>=', '<=') and not isinstance(field, IntField):
            raise ValueError('ordered comparisons require an int field')
        if condition.op == 'in':
            valid = isinstance(condition.value, list) and all(matches_field(field, value) for value in condition.value)
        else:
            valid = matches_field(field, condition.value)
        if not valid:
            raise ValueError(f'invalid {condition.op} value for {condition.field}')

    def check_effects(self, effects, conditions=None):
        unique_ids(effects, 'field')
        for effect in effects:
            field = self.state_schema.get(effect.field)
            if field is None:
                raise ValueError(f'unknown effect field: {effect.field}')
            if effect.op == 'set':
                if not matches_field(field, effect.value, bounded=True):
                    raise ValueError(f'invalid set effect for {effect.field}')
                continue
            if not isinstance(field, IntField) or type(effect.value) is not int:
                raise ValueError('delta requires an int field and operand')
            if conditions is not None and effect.value < 0:
                minimum = max(0, field.min) - effect.value
                if not any(c.field == effect.field and c.op == '>=' and c.value >= minimum for c in conditions):
                    raise ValueError(f'negative delta for {effect.field} needs a matching resource guard')


FIXTURES = Path(__file__).with_name('fixtures')
PRESETS = ('kanshan_drift', 'cultivation')


def load_preset(name: str) -> WorldConfig:
    if name not in PRESETS:
        raise ValueError('unknown world preset')
    return WorldConfig.model_validate_json((FIXTURES / f'{name}.json').read_bytes())


if __name__ == '__main__':
    schema = json.dumps(WorldConfig.model_json_schema(), ensure_ascii=False, indent=2)
    Path(__file__).with_name('world_config.schema.json').write_text(schema + '\n', encoding='utf-8')
