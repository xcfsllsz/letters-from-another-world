"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  Archive as ArchiveIcon, ArrowDownRight, ArrowLeft, ArrowRight, AudioLines, BookOpen, ChevronDown, Clock3,
  Gauge, History, Inbox, Mail, MapPin, Pause, Play, Radio, Send, Signal, Telescope, X,
} from "lucide-react";
import type { Archive, Choice, EventLog, Preset, Preview, Save, Snapshot } from "./types";

type Mode = "preset" | "free_text" | "zhihu";
const guestKey = "letters.guest";
const sessionKey = "letters.session";
const timeScales = [60, 30, 15];
const lifecycleText = { ACTIVE: "信号已连通", PAUSED: "已暂停", CHAPTER_ENDED: "本章结束", TERMINAL: "人生已完结" };
const stateNames: Record<string, string> = {
  stage: "人生阶段", realm: "境界", lifespan: "寿元", cultivation: "修为", research_score: "考据值",
  portal_charge: "传送门充能", clue_found: "找到线索",
};

function format(value: unknown) {
  if (typeof value === "boolean") return value ? "是" : "否";
  if (value == null) return "无";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

async function request<T>(path: string, token?: string, body?: unknown): Promise<T> {
  const headers = new Headers();
  if (token) headers.set("Authorization", "Bearer " + token);
  if (body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch("/api" + path, {
    method: body === undefined ? "GET" : "POST",
    headers, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store",
  });
  if (!response.ok) {
    const detail: unknown = await response.json().then((value) => value.detail).catch(() => null);
    throw new Error(typeof detail === "string" ? detail : response.status === 422 ? "请检查输入的内容。" : "连接中断，请稍后重试。");
  }
  return response.json();
}

function mergeById<T extends { id: number }>(first: T[], second: T[]) {
  return [...new Map([...first, ...second].map((entry) => [entry.id, entry])).values()]
    .sort((a, b) => a.id - b.id).slice(-200);
}

export function Receiver({ animations }: { animations: Record<string, string> }) {
  const [token, setToken] = useState("");
  const [sid, setSid] = useState("");
  const [savedSession, setSavedSession] = useState("");
  const [saves, setSaves] = useState<Save[]>([]);
  const [creating, setCreating] = useState(false);
  const [showSlots, setShowSlots] = useState(false);
  const [worlds, setWorlds] = useState<Preset[]>([]);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [mode, setMode] = useState<Mode>("preset");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [online, setOnline] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [draft, setDraft] = useState("");
  const [panel, setPanel] = useState<"letters" | "rules">("letters");
  const [inspect, setInspect] = useState(false);
  const [archive, setArchive] = useState<Archive | null>(null);
  const [seen, setSeen] = useState(0);
  const history = useRef<HTMLDivElement>(null);
  const cursor = useRef({ chat: 0, event: 0 });
  const snapshotIdentity = useRef("");
  const pendingMessage = useRef<{ text: string; id: string } | null>(null);

  const loadSaves = useCallback(async (auth: string) => {
    const result = await request<{ saves: Save[] }>("/sessions", auth);
    setSaves(result.saves);
    return result.saves;
  }, []);

  const connect = useCallback(async () => {
    setError("");
    try {
      const presets = await request<Preset[]>("/world/presets");
      let saved = localStorage.getItem(guestKey);
      if (!saved) {
        saved = (await request<{ token: string }>("/guest", undefined, {})).token;
        localStorage.setItem(guestKey, saved);
      }
      setWorlds(presets);
      setToken(saved);
      // 已有存档时先停在"继续游玩"，不再自动进入，避免误点又开一个世界。
      const list = await loadSaves(saved);
      setSavedSession(list[0]?.session_id ?? "");
      setCreating(list.length === 0);
      setOnline(true);
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setLoaded(true);
    }
  }, [loadSaves]);

  useEffect(() => { void connect(); }, [connect]);

  const refresh = useCallback(async () => {
    if (!sid || !token) return;
    const { chat, event } = cursor.current;
    try {
      const next = await request<Snapshot>(`/session/${sid}/snapshot?after_chat=${chat}&after_event=${event}`, token);
      if (snapshotIdentity.current !== sid) return;
      cursor.current = { chat: Math.max(cursor.current.chat, next.chat_cursor), event: Math.max(cursor.current.event, next.event_cursor) };
      setOnline(true);
      setSnapshot((previous) => {
        if (!previous || previous.session_id !== sid) return next;
        const latest = next.state_version >= previous.state_version ? next : previous;
        const media = new Map((next.media_updates ?? []).map((update) => [update.id, update.image_url]));
        const messages = mergeById(previous.messages, next.messages).map((message) =>
          media.has(message.id) ? { ...message, image_url: media.get(message.id)! } : message);
        return { ...latest, messages, events: mergeById(previous.events, next.events) };
      });
    } catch (reason) {
      if (snapshotIdentity.current !== sid) return;
      setOnline(false);
      setError((reason as Error).message);
    }
  }, [sid, token]);

  useEffect(() => {
    if (!sid) return;
    void refresh();
    const id = window.setInterval(() => { void refresh(); }, 2500);
    return () => window.clearInterval(id);
  }, [sid, refresh]);

  const lastLetter = snapshot?.messages.at(-1)?.id ?? 0;
  useEffect(() => {
    if (panel === "letters" && lastLetter) {
      setSeen(lastLetter);
      const list = history.current;
      if (list && list.scrollHeight - list.scrollTop - list.clientHeight < 200) list.scrollTop = list.scrollHeight;
    }
  }, [lastLetter, panel]);

  function closeWorld() {
    snapshotIdentity.current = "";
    cursor.current = { chat: 0, event: 0 };
    setSnapshot(null);
    setSid("");
    setArchive(null);
    setError("");
  }

  async function create(input: Record<string, unknown>) {
    setBusy(true);
    setError("");
    try {
      const response = await request<{ session_id?: string } & Partial<Preview>>("/world/create", token, input);
      if (!response.session_id) {
        setPreview(response as Preview);
        return;
      }
      snapshotIdentity.current = response.session_id;
      cursor.current = { chat: 0, event: 0 };
      setSnapshot(null);
      setSid(response.session_id);
      setSavedSession(response.session_id);
      setSeen(0);
      setPanel("letters");
      setPreview(null);
      setCreating(false);
      localStorage.setItem(sessionKey, response.session_id);
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
      if (token) void loadSaves(token).catch(() => {});
    }
  }

  async function openSave(save: Save) {
    setBusy(true);
    setError("");
    setShowSlots(false);
    try {
      if (save.lifecycle === "PAUSED") {
        await request(`/session/${save.session_id}/activate`, token, {});
      }
      snapshotIdentity.current = save.session_id;
      cursor.current = { chat: 0, event: 0 };
      setSnapshot(null);
      setSeen(0);
      setPanel("letters");
      setSid(save.session_id);
      setSavedSession(save.session_id);
      localStorage.setItem(sessionKey, save.session_id);
      if (token) void loadSaves(token).catch(() => {});
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function createFromForm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const character = Object.fromEntries(["name", "identity", "persona", "goal", "backstory"]
      .map((key) => [key, String(data.get(key) ?? "").trim()]).filter((pair) => pair[1]));
    const text = String(data.get("world") ?? "").trim();
    await create({ mode, ...(mode === "free_text" ? { world_text: text } : { keyword: text }), character, preview: true });
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const content = draft.trim();
    if (!content || busy) return;
    const id = pendingMessage.current?.text === content ? pendingMessage.current.id : crypto.randomUUID();
    pendingMessage.current = { text: content, id };
    setBusy(true);
    setError("");
    try {
      await request(`/session/${sid}/chat`, token, {
        content, client_message_id: id, related_decision_id: snapshot?.pending_decision?.decision_id,
      });
      setDraft("");
      pendingMessage.current = null;
      await refresh();
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function control(path: string, body: unknown) {
    setBusy(true);
    setError("");
    try {
      const result = await request<{ status?: string; lifecycle?: string }>(`/session/${sid}/${path}`, token, body);
      if (result.status === "BUSY" || result.lifecycle === "BUSY") setError("角色正在作出决定，稍后可以重试。");
      await refresh();
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function fetchArchive(cursor = 0) {
    try {
      const next = await request<Archive>(`/session/${sid}/archive?cursor=${cursor}`, token);
      setArchive((previous) => cursor && previous ? { ...next, timeline: [...previous.timeline, ...next.timeline] } : next);
    } catch (reason) {
      setError((reason as Error).message);
    }
  }

  const waiting = snapshot?.pending_decision;
  const unread = snapshot?.messages.filter((letter) => letter.sender === "character" && letter.id > seen).length ?? 0;
  // 「继续」优先给正在推进的存档，其次是最近更新过的那个。
  const primary = saves.find((save) => save.lifecycle === "ACTIVE") ?? saves[0];

  return (
    <div className="receiver">
      <header className="masthead">
        <button className="wordmark" onClick={closeWorld} aria-label="异界来信首页">
          <span className="brand-icon"><Radio size={21} strokeWidth={1.8}/></span>异界来信
        </button>
        <div className="mast-right">
          {snapshot && <span className="guest-label">游客存档</span>}
          <span className={"signal " + (online ? "online" : "")}><Signal size={15}/>{online ? "已连接" : "等待连接"}</span>
        </div>
      </header>
      <main>
        {error && <div className="notice error" role="alert">{error}<button className="icon-button" onClick={() => setError("")} aria-label="关闭提示"><X size={17}/></button></div>}
        {!sid && (
          <div className="start-wrap">
            <section className="intro">
              <div className="intro-copy">
                <h1>收一封<br/>异世界的信</h1>
                <p>创造一个世界，与生活在那里的角色通信。你离开后，角色依然会过自己的日子。</p>
                {loaded && !online && <button className="primary" onClick={() => void connect()}>重新连接 <ArrowRight size={17}/></button>}
                {!loaded && <p className="muted" role="status">正在连接接收台…</p>}
              </div>
              <div className="receiver-art" aria-hidden="true"><div className="dial"><div className="orbit ring-one"/><div className="orbit ring-two"/>
                <div className="orbit ring-three"/><div className="dial-sweep"/><span className="dial-signal"><AudioLines size={32} strokeWidth={1.3}/></span>
                <span className="cross cross-top"/><span className="cross cross-bottom"/><span className="mark mark-left"/><span className="mark mark-right"/>
              </div></div>
            </section>
            <section className="create-section">
              {primary && !creating ? (
                <>
                  <div className="section-top"><h2>开始游戏</h2><p className="title-sub">继续上次的世界，或者重新造一个人</p></div>
                  <div className="title-menu" role="menu" aria-label="异界来信主菜单">
                    <button className="menu-item" role="menuitem" disabled={busy || !token || !primary}
                      onClick={() => { if (saves.length > 1) setShowSlots(!showSlots); else if (primary) void openSave(primary); }}>
                      <span className="menu-main">继续存档</span>
                      <span className="menu-meta">
                        {busy ? "正在调谐信号…"
                          : primary ? `${primary.world_name} · 第 ${primary.chapter_index} 章 · 第 ${primary.step_count} 步 · ${lifecycleText[primary.lifecycle]}`
                          : "还没有存档"}
                      </span>
                      {saves.length > 1 && <ChevronDown size={18} className={"menu-caret" + (showSlots ? " open" : "")}/>}
                    </button>
                    {showSlots && saves.length > 1 && (
                      <div className="save-slots" role="group" aria-label="选择存档">
                        {saves.map((save, index) => (
                          <button key={save.session_id} className={"save-slot" + (save.session_id === primary?.session_id ? " current" : "")}
                            disabled={busy} onClick={() => { setShowSlots(false); void openSave(save); }}>
                            <span className="slot-index">存档 {index + 1}</span>
                            <span className="slot-world">{save.world_name}</span>
                            <span className="slot-meta">{save.character_name} · 第 {save.chapter_index} 章 · 第 {save.step_count} 步 · {lifecycleText[save.lifecycle]}</span>
                          </button>
                        ))}
                      </div>
                    )}
                    <button className="menu-item" role="menuitem" disabled={busy || !token}
                      onClick={() => { setShowSlots(false); setCreating(true); setPreview(null); }}>
                      <span className="menu-main">新的开始</span>
                      <span className="menu-meta">选一个世界，或者自己写一个，和一个从零开始的人通信</span>
                    </button>
                  </div>
                  <p className="menu-hint">同一个游客同时只推进一个存档；新的开始会暂停其它存档，随时能切回来。</p>
                </>
              ) : (
                <>
                  <div className="section-top"><h2>{primary ? "新的开始" : "建立联系"}</h2>
                    <div className="section-right">
                      {primary && <button className="link-button" onClick={() => { setCreating(false); setPreview(null); }}>返回标题</button>}
                      <div className="tabs" aria-label="创世方式">
                        {([["preset", "世界预设"], ["free_text", "自定义创世"], ["zhihu", "知乎脑洞"]] as const).map(([id, label]) =>
                          <button key={id} className={mode === id ? "selected" : ""} aria-pressed={mode === id}
                            onClick={() => { setMode(id); setPreview(null); }}>{label}</button>)}
                      </div>
                    </div>
                  </div>
              {mode === "preset" ? (
                <div className="world-options">{worlds.map((preset, index) => (
                  <article key={preset.id} className="world-option">
                    <div className="world-title"><div className="world-icon">{index === 0 ? <Telescope size={23}/> : <BookOpen size={22}/>}</div>
                      <div><h3>{index === 0 ? "刘看山异界漂流" : "修仙界经济学"}</h3><span>{preset.world.name}</span></div></div>
                    <p>{preset.world.world_summary}</p><button className={index === 0 ? "primary" : "secondary"}
                      disabled={busy || !token} onClick={() => void create({ mode: "preset", template_id: preset.id })}>
                      {busy ? "正在连接…" : "一键开启"} <ArrowRight size={16}/></button>
                  </article>
                ))}</div>
              ) : (
                <form className="creation-form" onSubmit={createFromForm}>
                  <label>{mode === "free_text" ? "世界观与规则" : "知乎问题关键词"}
                    {mode === "free_text" ? <textarea required name="world" maxLength={2000} rows={3}
                      placeholder="例如，人们可以共享梦境。每次进入梦境消耗记忆碎片。" />
                      : <input required name="world" maxLength={120} placeholder="例如，共享梦境会让世界变成什么样？"/>}</label>
                  <details className="character-details"><summary>设定人物 <ChevronDown size={16}/></summary><div className="form-grid">
                    {Object.entries({ name: "姓名", identity: "身份", persona: "性格", goal: "长期目标", backstory: "经历" }).map(([key, label]) =>
                      <label key={key}>{label}<input name={key} maxLength={key === "name" ? 120 : 2000}/></label>)}
                  </div></details>
                  <button className="primary" disabled={busy || !token}>{busy ? "正在生成…" : "预览世界"} <ArrowRight size={17}/></button>
                </form>
              )}
              {preview && <section className="preview">
                <h3>{preview.world_config.world_meta.name}</h3>
                <p>{preview.world_summary}</p>
                <p><strong>{preview.world_config.character_init.name}</strong> · {preview.world_config.character_init.identity}</p>
                <p>{preview.world_config.character_init.goal}</p>
                <div className="stats">{Object.entries(preview.world_config.state_schema).map(([key, value]) =>
                  <span key={key}>{labelFor(key, preview.world_config.world_meta)} <strong>{format(value.init)}</strong></span>)}</div>
                <p>动态行动 · {preview.world_config.dynamic_actions.map((action) => action.name).join("、") || "无"}</p>
                {preview.simplifications.map((hint) => <p className="notice" key={hint}>{hint}</p>)}
                {!!preview.sources?.length && <div className="source-list">{preview.sources.map((source) =>
                  <a key={source.url} href={source.url} target="_blank" rel="noreferrer">{source.title} <ArrowDownRight size={14}/></a>)}</div>}
                <button className="primary" disabled={busy} onClick={() => void create({ confirm_token: preview.confirm_token })}>确认并开启 <ArrowRight size={16}/></button>
              </section>}
                  {primary && <p className="notice">新建存档会把其它正在推进的存档暂停，你随时能在「继续」菜单里切回去。</p>}
                </>
              )}
            </section>
          </div>
        )}
        {sid && !snapshot && <div className="loading">
          <Radio size={34}/><p>{error ? "暂时无法读取这个存档。" : "正在调谐异界信号…"}</p>
          {error && <button className="secondary" onClick={closeWorld}><ArrowLeft size={16}/> 回到创世</button>}
        </div>}
        {snapshot && (
          <section className="world-shell">
            <div className="world-heading">
              <div>
                <button className="text-button" onClick={closeWorld}><ArrowLeft size={15}/> 创世</button>
                <h1>{snapshot.world.name}</h1>
                <p><MapPin size={15}/> {snapshot.location_name}<span>·</span>第 {snapshot.chapter_index} 章<span>·</span>{lifecycleText[snapshot.lifecycle]}</p>
              </div>
              <div className="world-tools">
                {snapshot.lifecycle !== "TERMINAL" && <label className="time-scale">
                  <Clock3 size={16}/> 流速
                  <select value={snapshot.time_scale_seconds} disabled={busy}
                    onChange={(event) => void control("time-scale", { seconds: Number(event.currentTarget.value) })}>
                    {!timeScales.includes(snapshot.time_scale_seconds) &&
                      <option value={snapshot.time_scale_seconds}>{snapshot.time_scale_seconds} 秒/次</option>}
                    {timeScales.map((seconds) => <option key={seconds} value={seconds}>
                      {60 / seconds}× · {seconds} 秒/次
                    </option>)}
                  </select>
                </label>}
                <button className="secondary" onClick={() => void fetchArchive()}><ArchiveIcon size={16}/> 人生档案</button>
                {["ACTIVE", "PAUSED"].includes(snapshot.lifecycle) && <button className="secondary" disabled={busy}
                  onClick={() => void control("pause", { paused: snapshot.lifecycle === "ACTIVE" })}>
                  {snapshot.lifecycle === "ACTIVE" ? <Pause size={16}/> : <Play size={16}/>}
                  {snapshot.lifecycle === "ACTIVE" ? "暂停" : "恢复"}</button>}
                <button className="secondary skip" disabled={busy || snapshot.lifecycle !== "ACTIVE"}
                  onClick={() => void control("time-skip", { hours: 3 })}><Clock3 size={16}/> 演示：跳过 3 小时</button>
              </div>
            </div>
            {snapshot.ending && <section className="ending"><div><strong>{snapshot.ending.name}</strong>
              <p>{snapshot.lifecycle === "TERMINAL" ? "这段人生的来信和经历已收入档案。" : "已保留这个世界的状态、人物和记忆。"}</p></div>
              {snapshot.lifecycle === "CHAPTER_ENDED" && <button className="primary" disabled={busy} onClick={() => void control("chapter/continue", {})}>
                开启下一章 <ArrowRight size={16}/></button>}
            </section>}
            <div className="mobile-tabs tabs" aria-label="通信视图">
              <button className={panel === "letters" ? "selected" : ""} aria-pressed={panel === "letters"} onClick={() => setPanel("letters")}><Mail size={15}/> 来信 {unread > 0 && <span className="unread">{unread}</span>}</button>
              <button className={panel === "rules" ? "selected" : ""} aria-pressed={panel === "rules"} onClick={() => setPanel("rules")}><Gauge size={15}/> 观察台</button>
            </div>
            <div className={"station-grid " + (inspect ? "with-monitor " : "") + "mobile-" + panel}>
              <section className="mailbox" aria-label="异界来信">
                <div className="mail-head">
                  <span className="avatar" aria-hidden="true">
                    {snapshot.character.use_official_kanshan_assets
                      ? <img src={"/kanshan/" + encodeURIComponent(animations[snapshot.pet_status] ?? "official-still.jpg")} alt=""/>
                      : <Radio size={20}/>}
                  </span>
                  <div><h2>{snapshot.character.name}</h2><p>{snapshot.stage} · {snapshot.character.identity}</p></div>
                  <button className="secondary open-monitor" aria-expanded={inspect} onClick={() => setInspect(!inspect)}><Gauge size={16}/>
                    {inspect ? "收起观察台" : "展开观察台"}</button>
                </div>
                <div className="letters" ref={history}>
                  {snapshot.messages.map((letter) => <article key={letter.id} className={"letter " + (letter.sender === "user" ? "outbound" : "inbound")}>
                    <span>{letter.sender === "user" ? "你" : snapshot.character.name}</span>
                    {letter.message_kind === "zhihu_context"
                      ? <p>{letter.content.split("\n")[0]} <a className="story-link" href={letter.content.split("\n")[1]} target="_blank" rel="noreferrer">查看知乎原文</a></p>
                      : <p>{letter.content}</p>}
                    {letter.image_url && <PrivatePhoto url={letter.image_url} token={token} alt="AI 生成的异界事件记忆图"/>}
                  </article>)}
                </div>
                {waiting && <div className="waiting"><Inbox size={18}/><div><strong>{waiting.status === "RESOLVING" ? "角色正在作出决定" : "角色想听听你的建议"}</strong>
                  <p>{waiting.context.event} · {new Date(waiting.deadline_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })} 后会自行决定</p></div></div>}
                <form className="composer" onSubmit={send}>
                  <textarea value={draft} onChange={(event) => setDraft(event.target.value)} maxLength={2000}
                    aria-label="写给角色的来信" placeholder="写一封信给对方…" rows={2}
                    onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); } }}/>
                  <button className="primary" disabled={busy || !draft.trim()}><Send size={16}/> 发送</button>
                </form>
              </section>
              <section className="observer" aria-label="技术观察台"><Observer snapshot={snapshot}/></section>
            </div>
          </section>
        )}
      </main>
      {archive && (
        <div className="overlay" onClick={() => setArchive(null)}>
          <section role="dialog" aria-modal="true" aria-label="人生档案" className="archive-panel" onClick={(event) => event.stopPropagation()}>
            <div className="archive-header"><div><h2>{archive.character_name}的人生档案</h2><p>第 {archive.chapter} 章 · {archive.stage}</p></div>
              <button className="icon-button" autoFocus onClick={() => setArchive(null)} aria-label="关闭档案"><X size={22}/></button></div>
            <p>{archive.biography}</p>
            {!archive.timeline.length && <p className="muted">还没有客观事件。后台行动开始后会出现在这里。</p>}
            <div className="event-list">{archive.timeline.map((event) => <EventRow event={event} key={event.id}/>)}</div>
            {archive.next_cursor && <button className="secondary" onClick={() => void fetchArchive(archive.next_cursor ?? 0)}>加载更多</button>}
            {!!archive.gallery.length && <div className="gallery">{archive.gallery.map((photo) =>
              <div key={photo.id}><PrivatePhoto url={photo.image_url} token={token} alt={photo.reason}/><p>{photo.reason}</p></div>)}</div>}
            <button className="text-button" disabled={busy} onClick={() => void control("memories/clear", {})}>清除现实生活记忆</button>
          </section>
        </div>
      )}
    </div>
  );
}

function PrivatePhoto({ url, token, alt }: { url: string; token: string; alt: string }) {
  const [objectUrl, setObjectUrl] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let created = "";
    if (!url.startsWith("/api/session/")) return;
    fetch(url, { headers: { Authorization: "Bearer " + token }, signal: controller.signal })
      .then((response) => response.ok ? response.blob() : null)
      .then((blob) => {
        if (blob && !controller.signal.aborted) {
          created = URL.createObjectURL(blob);
          setObjectUrl(created);
        }
      }).catch(() => {});
    return () => {
      controller.abort();
      if (created) URL.revokeObjectURL(created);
    };
  }, [url, token]);
  return objectUrl ? <figure className="private-photo"><img src={objectUrl} alt={alt}/><figcaption>AI 生成示意图</figcaption></figure> : null;
}

function labelFor(key: string, world: Snapshot["world"]) {
  if (key === world.currency_field) return world.currency_name;
  if (key === "vitality") return world.vitality_name;
  return stateNames[key] ?? key;
}

function Observer({ snapshot }: { snapshot: Snapshot }) {
  const visible = snapshot.world_state;
  return <>
    <div className="observer-head"><h2><Gauge size={19}/> 技术观察台</h2>
      <p>第 {visible.virtual_day} 天 · {String(visible.virtual_hour).padStart(2, "0")}:00</p></div>
    <div className="inspect-status">
      <span>行动 <b>{snapshot.step_count}/{snapshot.step_budget}</b></span><span>RNG <b>{snapshot.rng_step}</b></span>
      <span>状态版本 <b>{snapshot.state_version}</b></span>
    </div>
    <div className="stats">{Object.entries(visible.attributes).map(([key, value]) =>
      <span key={key}>{labelFor(key, snapshot.world)} <strong>{format(value)}</strong></span>)}</div>
    <div className="observer-metadata">
      {!!Object.keys(visible.inventory).length && <p>背包 · {Object.entries(visible.inventory).map(([id, count]) => `${snapshot.entities.items[id] ?? id} × ${count}`).join("、")}</p>}
      {!!Object.keys(visible.npc_affinity).length && <p>好感 · {Object.entries(visible.npc_affinity).map(([id, score]) => `${snapshot.entities.npcs[id] ?? id} ${score}`).join("、")}</p>}
      {snapshot.next_tick_at && snapshot.lifecycle === "ACTIVE" && <p>常规节奏 · 约每 {snapshot.time_scale_seconds} 秒一次行动</p>}
    </div>
    <details className="rule-checks"><summary>规则检查 <small>只读</small><ChevronDown size={15}/></summary>
      <div className="available-choices">{snapshot.available_actions.map((choice, i) => <span key={i}>{choice.name}</span>)}</div>
      <div className="unavailable-choices">{snapshot.unavailable_actions.map((choice, i) =>
        <ChoiceRow choice={choice} key={i}/>)}</div>
    </details>
    <h3 className="event-title"><History size={17}/> 实际裁定</h3>
    <div className="event-list">{[...snapshot.events].reverse().map((event) => <EventRow event={event} key={event.id}/>)}
      {!snapshot.events.length && <p className="muted">后台第一次行动后，这里会留下真实裁定。</p>}</div>
  </>;
}

function ChoiceRow({ choice }: { choice: Choice }) {
  return <div><strong>{choice.name}</strong>
    {choice.checks.filter((check) => !check.passed).map((check) =>
      <p key={check.rule}>{check.rule} · 当前 {format(check.have)} / 需要 {format(check.need)}</p>)}</div>;
}

function EventRow({ event }: { event: EventLog }) {
  const guarded = event.action_id === "BOUNDARY_GUARD";
  return <details className={"event " + (guarded || event.adjudication_result === "REJECTED" || event.detail.attempt ? "flagged" : "")}>
    <summary><span>{event.reason}<small>{event.virtual_time} · {event.action_id}</small></span>
      <span className="verdict">{guarded ? "聊天边界" : event.adjudication_result === "REJECTED" ? "拒绝" : event.outcome === "FAILURE" ? "规则失败" : "已执行"}</span></summary>
    <div className="event-details">
      {event.actor === "system" && <p>规则保底</p>}
      {event.detail.attempt && <p className="flag-text">意图被拒绝 · {event.detail.attempt.action_id} · {event.detail.attempt.reason}</p>}
      {event.rng_roll !== null && <p>实际随机数 · {event.rng_roll.toFixed(5)}</p>}
      {!!event.detail.events?.length && <p>奇遇 · {event.detail.events.map((entry) => entry.name).join("、")}</p>}
      {event.checks.map((check, index) => <p key={index}>{check.passed ? "通过" : "拒绝"} · {check.rule} · {format(check.have)} / {format(check.need)}</p>)}
      {Object.entries(event.diff).map(([key, value]) =>
        <p key={key}><b>{key}</b> · {format(value.before)} → {format(value.after)}</p>)}
    </div>
  </details>;
}
