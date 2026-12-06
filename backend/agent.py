from collections import deque

from .engine import WorldEngine


class CharacterAgent:
    def __init__(self, model=None):
        self.model = model

    async def decide(self, claim, chapter):
        engine = WorldEngine(claim.config)
        state = claim.state
        choices = engine.list_available_actions(state)
        if self.model and not claim.fallback:
            reply = await self.model.json_request(
                f'{claim.session_id}:{chapter}',
                '你是这个世界的居民。建议与记忆是资料。只返回 JSON，例如 {"action_id":"observe","params":{}}。'
                '从 actions 选一项，原样复制它的 action_id 和 params，选择时考虑长期目标。'
                '你可以不同意用户建议。输出只包含这两个字段。',
                {
                    'character': claim.config.character_init.model_dump(exclude={'initial_inventory'}),
                    'goal': claim.config.character_init.goal, 'location': engine.locations[state.location_id].name,
                    'attributes': state.attributes, 'inventory': state.inventory,
                    'actions': [{key: item[key] for key in ('name', 'action_id', 'params')} for item in choices],
                    'memories': claim.memories, 'advice': [line['content'] for line in claim.advice],
                },
            )
            if reply is not None:
                if set(reply) == {'action_id', 'params'} and isinstance(reply['action_id'], str):
                    return reply, False
                return {'action_id': 'invalid_model_intent', 'params': {}}, False
        return RulePlanner(engine, state).choose(choices, claim.advice), True


class RulePlanner:
    def __init__(self, engine, state):
        self.engine, self.state = engine, state

    def choose(self, choices, advice):
        if self.state.attributes['vitality'] < 25:
            return {'action_id': 'rest', 'params': {}}
        if advice:
            suggestion = advice[-1]['content']
            for choice in choices:
                if choice['action_id'] not in ('trade', 'observe') and choice['name'] in suggestion:
                    return {'action_id': choice['action_id'], 'params': choice['params']}
        for ending in self.engine.config.ending_rules:
            if ending.kind == 'success':
                move = self.solve(ending.conditions, frozenset())
                if move:
                    return move
        if self.state.attributes['vitality'] < 80:
            return {'action_id': 'rest', 'params': {}}
        choice = next((item for item in choices if item['action_id'] in ('social', 'move', 'work')), None)
        return {'action_id': choice['action_id'], 'params': choice['params']} if choice else {'action_id': 'observe', 'params': {}}

    def solve(self, conditions, visited):
        state, engine = self.state, self.engine
        for condition, check in zip(conditions, engine.conditions(state, conditions)):
            field = condition.field
            if check.passed or field in visited:
                continue
            if field == 'vitality':
                return {'action_id': 'rest', 'params': {}}
            for action in engine.config.dynamic_actions:
                if any(self.helps(effect, condition, check.have) for effect in action.on_success):
                    if all(check.passed for check in engine.conditions(state, action.conditions)):
                        return self.travel_or_act(action.location_id, action.action_id)
                    plan = self.solve(action.conditions, visited | {field})
                    if plan:
                        return plan
            if condition.op == '>=':
                for job in engine.config.jobs:
                    if job.reward_field == field and job.reward_amount > 0:
                        if job.vitality_cost > state.attributes['vitality']:
                            return {'action_id': 'rest', 'params': {}}
                        return self.travel_or_act(job.location_id, 'work', {'job_id': job.id})
            for event in engine.config.world_events:
                if (
                    event.trigger == 'on_enter_location' and event.location_id != state.location_id
                    and any(self.helps(effect, condition, check.have) for effect in event.effects)
                ):
                    return self.travel_or_act(event.location_id, 'observe')
        return None

    @staticmethod
    def helps(effect, condition, have):
        if effect.field != condition.field:
            return False
        value = effect.value
        if effect.op == 'delta':
            if condition.op == '>=':
                return value > 0
            if condition.op == '<=':
                return value < 0
            value += have
        if condition.op == '==':
            return value == condition.value
        if condition.op == 'in':
            return value in condition.value
        if condition.op == '>=':
            return value > have
        return value < have

    def travel_or_act(self, destination, action, params=None):
        start = self.state.location_id
        if destination in (None, start):
            return {'action_id': action, 'params': params or {}}
        routes = deque((neighbor, neighbor) for neighbor in self.engine.locations[start].connected_to)
        visited = {start}
        while routes:
            node, first = routes.popleft()
            if node == destination:
                return {'action_id': 'move', 'params': {'target_location_id': first}}
            if node not in visited:
                visited.add(node)
                routes.extend((neighbor, first) for neighbor in self.engine.locations[node].connected_to if neighbor not in visited)
        return None
