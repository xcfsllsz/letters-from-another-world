export type Scalar = string | number | boolean;
export type Check = { rule: string; passed: boolean; have: unknown; need: unknown };
export type Choice = { action_id: string; name: string; params: Record<string, Scalar>; checks: Check[]; max_quantity?: number };
export type World = { name: string; theme: string; world_summary: string; currency_field: string; currency_name: string; vitality_name: string };
export type Character = { name: string; identity: string; persona: string; goal: string; use_official_kanshan_assets: boolean };
export type Preset = { id: string; world: World; character: Character };
export type Save = {
  session_id: string;
  world_name: string;
  character_name: string;
  chapter_index: number;
  step_count: number;
  lifecycle: "ACTIVE" | "PAUSED" | "CHAPTER_ENDED" | "TERMINAL";
  pet_status: string;
  time_scale_seconds: number;
  updated_at: string;
};
export type Letter = { id: number; sender: "user" | "character"; content: string; message_kind: string; image_url: string | null; created_at: string };
export type EventLog = {
  id: number; virtual_time: string; action_id: string; actor: string; reason: string; adjudication_result: string;
  outcome: string; checks: Check[]; rng_roll: number | null; params: Record<string, Scalar>;
  diff: Record<string, { before: unknown; after: unknown }>;
  detail: { attempt?: { action_id: string; reason: string; checks: Check[] }; trigger?: string; events?: { name: string }[] };
  image_url: string | null;
};
export type Snapshot = {
  session_id: string;
  world: World;
  character: Character;
  location_name: string;
  lifecycle: "ACTIVE" | "PAUSED" | "CHAPTER_ENDED" | "TERMINAL";
  ending: { name: string; kind: string } | null;
  stage: string;
  pet_status: string;
  state_version: number;
  step_count: number;
  step_budget: number;
  chapter_index: number;
  rng_step: number;
  next_tick_at: string | null;
  time_scale_seconds: number;
  world_state: { virtual_day: number; virtual_hour: number; attributes: Record<string, Scalar>; inventory: Record<string, number>; npc_affinity: Record<string, number> };
  entities: { items: Record<string, string>; npcs: Record<string, string> };
  pending_decision: { decision_id: string; status: string; deadline_at: string; context: { event: string; options: Choice[] } } | null;
  available_actions: Choice[];
  unavailable_actions: Choice[];
  messages: Letter[];
  media_updates: { id: number; image_url: string }[];
  events: EventLog[];
  chat_cursor: number;
  event_cursor: number;
};
export type Preview = {
  world_summary: string;
  fallback_used: boolean;
  simplifications: string[];
  confirm_token: string;
  sources: { title: string; url: string }[];
  world_config: {
    world_meta: World; character_init: Character;
    state_schema: Record<string, { init: Scalar }>;
    dynamic_actions: { name: string }[];
  };
};
export type Archive = {
  character_name: string; chapter: number; stage: string; biography: string;
  timeline: EventLog[]; gallery: { id: number; image_url: string; reason: string }[]; next_cursor: number | null;
};
