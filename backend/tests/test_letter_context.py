"""回信上下文的三条约束：频道消息不算角色发言、回信要接住上一句、记忆按相关度取。"""
from fastapi.testclient import TestClient

from backend.db import add_message, utc_now
from backend.dsl import load_preset
from backend.executor import SessionExecutor, rank_memories
from backend.db import Database
from backend.main import create_app


def token(client):
    return {'Authorization': 'Bearer ' + client.post('/api/guest').json()['token']}


def preset(client, headers):
    world = client.post('/api/world/create', json={'mode': 'preset', 'template_id': 'cultivation'},
                        headers=headers)
    assert world.status_code == 200
    return '/api/session/' + world.json()['session_id']


class RecordingModel:
    """记录回信请求的假模型：只看 prompt 里有什么，不产生真实调用。"""

    configured = True

    def __init__(self):
        self.calls = []

    async def json_request(self, scope, instruction, payload, **kwargs):
        self.calls.append({'scope': scope, 'instruction': instruction, 'payload': payload, 'kwargs': kwargs})
        return {'letter': '我在闭关洞府，刚坐下。你问的那件事，我得再想想。'}


def test_channel_news_is_kept_out_of_character_voice(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        headers = token(client)
        base = preset(client, headers)
        sid = base.split('/')[-1]
        database = client.app.state.world_service.database
        with database.connection(write=True) as db:
            add_message(db, sid, 'character',
                        '异界收信台转来一条你们那边的知乎热榜：某地新闻标题\nhttps://example.invalid/1',
                        kind='zhihu_context')
        model = RecordingModel()
        client.app.state.world_service.agent.model = model
        response = client.post(base + '/chat', headers=headers,
                               json={'content': '知道的吧', 'client_message_id': 'letter-001'})
        assert response.status_code == 200
        call = model.calls[0]
        payload = call['payload']
        # 频道的新闻不是角色说过的话，不能进最近来信，也不能把自己的旧信顶掉
        assert all('热榜' not in letter for letter in payload['recent_letters'])
        assert all('热榜' not in opening for opening in payload['avoid_openings'])
        assert '热榜' in payload['channel_news']
        # 回信要说明自己在接哪一句，并且上一句是问句时必须先回答
        assert '信号接通' in payload['replying_to']
        assert payload['answer_first'] is True
        assert '先直接回应' in call['instruction']
        # 三个字的回信不该被逼成一句敷衍
        assert '一到三句' in call['instruction']
        assert call['kwargs']['temperature'] == 0.85


def test_memory_retrieval_prefers_relevant_and_important():
    rows = [
        {'summary': '洞府石壁上有些旧的刻痕', 'importance': 1},
        {'summary': '今天在坊市看到卖聚气丹的摊位', 'importance': 1},
        {'summary': '林长老说筑基前要把修为堆到一百', 'importance': 3},
    ]
    ranked = rank_memories(rows, ['筑基还差多少修为？'])
    assert ranked[0] == '林长老说筑基前要把修为堆到一百'
    assert len(ranked) == 3


def test_claim_retrieves_relevant_memory_not_just_latest(tmp_path):
    database = Database(tmp_path / 'memory.db')
    database.initialize()
    sid = database.create_session('alice', load_preset('cultivation'), seed=1)
    with database.connection(write=True) as db:
        for index in range(6):
            db.execute("INSERT INTO memories(session_id, memory_type, summary, importance) VALUES (?,?,?,?)",
                       (sid, 'world_event', f'最近的琐事 {index}', 1))
        db.execute("INSERT INTO memories(session_id, memory_type, summary, importance) VALUES (?,?,?,?)",
                   (sid, 'world_event', '林长老说筑基前要把修为堆到一百', 3))
        add_message(db, sid, 'user', '筑基还差多少修为？', kind='chat', client_id='memory-001', now=utc_now())
    claim = SessionExecutor(database).claim(sid, 'DEMO_SKIP')
    assert claim.memories[0] == '林长老说筑基前要把修为堆到一百'
    assert all('最近的琐事' in summary or '林长老' in summary for summary in claim.memories)


class AskingModel:
    """开场信里故意带一个问句，验证后处理会把它裁掉。"""

    configured = True

    def __init__(self):
        self.calls = []

    async def json_request(self, scope, instruction, payload, **kwargs):
        self.calls.append(payload)
        return {'letter': '新一章了。外面雨停了。你那边呢？'}


def test_chapter_opening_does_not_ask_about_previous_chapter(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        headers = token(client)
        base = preset(client, headers)
        sid = base.split('/')[-1]
        with client.app.state.world_service.database.connection(write=True) as db:
            db.execute("UPDATE sessions SET lifecycle='CHAPTER_ENDED' WHERE session_id=?", (sid,))
        assert client.post(base + '/chapter/continue', headers=headers).json() == {
            'chapter_index': 2, 'continued': True,
        }
        letter = client.get(base + '/snapshot', headers=headers).json()['messages'][-1]
        assert letter['sender'] == 'character'
        assert '上次说到哪里' not in letter['content']
        assert not letter['content'].rstrip().endswith(('？', '?'))


def test_chapter_opening_strips_model_question(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        headers = token(client)
        base = preset(client, headers)
        sid = base.split('/')[-1]
        model = AskingModel()
        client.app.state.world_service.agent.model = model
        with client.app.state.world_service.database.connection(write=True) as db:
            db.execute("UPDATE sessions SET lifecycle='CHAPTER_ENDED' WHERE session_id=?", (sid,))
        client.post(base + '/chapter/continue', headers=headers)
        assert model.calls and model.calls[0]['chapter'] == 2
        letter = client.get(base + '/snapshot', headers=headers).json()['messages'][-1]['content']
        assert letter == '新一章了。外面雨停了。'


class EchoModel:
    """模拟顺着「你说的那个」附和的模型。"""

    configured = True

    def __init__(self, letter):
        self.letter = letter
        self.calls = []

    async def json_request(self, scope, instruction, payload, **kwargs):
        self.calls.append({'instruction': instruction, 'payload': payload})
        return {'letter': self.letter}


def test_terse_message_is_not_echoed_back_as_agreement(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        headers = token(client)
        base = preset(client, headers)
        model = EchoModel('你说的那个也可能，我心里记下了，回头再翻目录册对照一遍。')
        client.app.state.world_service.agent.model = model
        client.post(base + '/chat', headers=headers,
                    json={'content': '又可能', 'client_message_id': 'terse-001'})
        call = model.calls[0]
        assert call['payload']['terse'] is True
        assert '几个字' in call['instruction']
        letter = client.get(base + '/snapshot', headers=headers).json()['messages'][-1]['content']
        assert letter == '你这条我没看明白，是想说什么？'
        assert '你说的那个' not in letter


def test_normal_message_keeps_the_model_reply(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        headers = token(client)
        base = preset(client, headers)
        model = EchoModel('我在这边翻旧书，看到一页画着相似的花纹。')
        client.app.state.world_service.agent.model = model
        client.post(base + '/chat', headers=headers,
                    json={'content': '我在驿站看到一本书，封皮上有奇怪的花纹，你见过吗？',
                          'client_message_id': 'normal-001'})
        assert model.calls[0]['payload']['terse'] is False
        letter = client.get(base + '/snapshot', headers=headers).json()['messages'][-1]['content']
        assert '花纹' in letter
