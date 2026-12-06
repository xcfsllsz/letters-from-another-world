-- 1. 会话与人生章节主表
CREATE TABLE IF NOT EXISTS sessions (
    lifecycle TEXT NOT NULL DEFAULT 'ACTIVE',
    next_tick_at TEXT,
    time_scale_seconds INTEGER NOT NULL DEFAULT 60,
    state_version INTEGER NOT NULL DEFAULT 0,
    active_execution_id TEXT,
    lease_until TEXT,
    rng_algorithm TEXT NOT NULL DEFAULT 'sha256_v1',
    ending_json TEXT,
    total_steps INTEGER NOT NULL DEFAULT 0,
    recovery_count INTEGER NOT NULL DEFAULT 0,
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    world_config_json TEXT NOT NULL,     -- 经 Schema 校验后的完整世界配置
    pet_status TEXT NOT NULL DEFAULT 'IDLE', -- IDLE, EXPLORING, WAITING_FOR_USER, RESTING, WORKING_OR_READING, TRAINING_OR_HAPPY, CHAPTER_ENDED
    chapter_index INTEGER NOT NULL DEFAULT 1,
    step_count INTEGER NOT NULL DEFAULT 0,
    step_budget INTEGER NOT NULL DEFAULT 20,
    rng_seed INTEGER NOT NULL,
    rng_step INTEGER NOT NULL DEFAULT 0, -- 持久化随机数步数，避免重启重复掷骰
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 2. 世界客观状态表（严禁聊天接口写入，仅 WorldEngine 事务内更新）
CREATE TABLE IF NOT EXISTS world_states (
    session_id TEXT PRIMARY KEY,
    virtual_day INTEGER NOT NULL DEFAULT 1,
    virtual_hour INTEGER NOT NULL DEFAULT 8,
    location_id TEXT NOT NULL,
    dynamic_state_json TEXT NOT NULL,    -- 对应 state_schema 中的所有动态字段当前值
    inventory_json TEXT NOT NULL,        -- {"item_id": quantity}
    shop_stocks_json TEXT NOT NULL,      -- {"shop_id": {"item_id": stock}}
    npc_affinity_json TEXT NOT NULL,     -- {"npc_id": score}
    FOREIGN KEY (session_id) REFERENCES sessions(session_id)
);

-- 3. 待决策事件表（解决定时调度、用户回复、时间跳跃的并发冲突与异常恢复）
CREATE TABLE IF NOT EXISTS pending_decisions (
    deadline_virtual_hour INTEGER,
    resolved_at TEXT,
    trigger_source TEXT,
    decision_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING', -- PENDING, RESOLVING, RESOLVED, FAILED_FALLBACK
    prompt_context_json TEXT NOT NULL,   -- 触发求助的客观情境与可选行动列表
    deadline_at DATETIME NOT NULL,       -- 超时截止时间
    resolving_at DATETIME,               -- 进入 RESOLVING 的时间戳（用于检测卡死）
    retry_count INTEGER NOT NULL DEFAULT 0,
    execution_id TEXT UNIQUE,            -- 唯一执行 ID，防止异常恢复时重复结算
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id)
);

-- 4. 追加式、可追溯的客观事件与裁定日志（技术观察视角真实数据源）
CREATE TABLE IF NOT EXISTS event_logs (
    outcome TEXT,
    event_detail_json TEXT,
    rng_step_before INTEGER,
    rng_step_after INTEGER,
    state_version_before INTEGER,
    state_version_after INTEGER,
    chapter_index INTEGER,
    decision_id TEXT,
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    execution_id TEXT UNIQUE,            -- 幂等键，确保同一决策绝不重复入账
    virtual_time TEXT NOT NULL,          -- 如 "Day 1 · 14:00"
    action_id TEXT NOT NULL,
    actor TEXT NOT NULL,                 -- character / system
    params_json TEXT,
    conditions_checked_json TEXT,        -- 逐条记录前置条件校验结果
    rng_roll REAL,                       -- 实际掷出的随机数（若有）
    adjudication_result TEXT NOT NULL,   -- APPROVED / REJECTED
    reason TEXT NOT NULL,
    state_diff_json TEXT,                -- 实际状态变更前后对比
    is_milestone BOOLEAN DEFAULT 0,
    image_url TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id)
);

-- 5. 跨世界通信消息表（用户日常视角）
CREATE TABLE IF NOT EXISTS chat_messages (
    client_message_id TEXT,
    consumed_execution_id TEXT,
    related_event_id INTEGER,
    message_kind TEXT NOT NULL DEFAULT 'chat',
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    sender TEXT NOT NULL,                -- 'user' | 'character'
    content TEXT NOT NULL,
    image_url TEXT,
    related_decision_id TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id)
);

-- 6. 长期记忆表（区分异界经历与用户现实生活）
CREATE TABLE IF NOT EXISTS memories (
    followed_up_at TEXT,
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    memory_type TEXT NOT NULL,           -- 'world_event' | 'user_real_life'
    summary TEXT NOT NULL,
    importance INTEGER DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS one_open_decision
ON pending_decisions(session_id)
WHERE status IN ('PENDING', 'RESOLVING');

CREATE UNIQUE INDEX IF NOT EXISTS one_decision_settlement
ON event_logs(decision_id) WHERE decision_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS chat_idempotency
ON chat_messages(session_id, client_message_id)
WHERE client_message_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS due_sessions ON sessions(lifecycle, next_tick_at);

CREATE INDEX IF NOT EXISTS due_decisions ON pending_decisions(status, deadline_at);

CREATE INDEX IF NOT EXISTS session_events ON event_logs(session_id, id);

CREATE INDEX IF NOT EXISTS session_messages ON chat_messages(session_id, id);

CREATE TABLE IF NOT EXISTS image_jobs (
    event_id BIGINT PRIMARY KEY REFERENCES event_logs(id),
    status TEXT NOT NULL,
    started_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_usage (
    scope TEXT NOT NULL,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scope, day)
);
