# -*- coding: utf-8 -*-
"""
OneBot 聊天与 deepseek-pet 内核之间的适配层。

原有 deepseek-pet 脚本是同步的 CLI 单用户程序；肥鱼 Super 是异步的
FastAPI/OneBot 服务，需要：
  1. 数据文件跟随后端数据库所在目录（测试时用临时目录，互不污染）；
  2. 模型调用仍走肥鱼 Super 的 `ChatModel`（统一 API 地址/Key/超时）；
  3. 每个 QQ 会话的短期记忆相互隔离（避免私聊/群聊互相串上下文）；
  4. 不阻塞事件循环的本地状态读写（这些 JSON 很小，同步即可）。
"""

import threading
from pathlib import Path

from . import brain as brain_state
from . import password as password_state
from . import pet as pet_state
from .tone import COMFORT_PROMPT, MOOD_TONE_PROMPTS

# 同一进程内并发会话会同时读写状态文件，用可重入锁串行化读-改-写
_LOCK = threading.RLock()


def configure_data_dir(data_dir) -> None:
    """把宠物状态文件放到与肥鱼 Super 数据库相同的目录下。

    默认（未调用时）仍在仓库根的 `data/` 目录。
    """
    data_dir = Path(data_dir)
    pet_state.DATA_PATH = str(data_dir / "pet_state.json")
    brain_state.BRAIN_PATH = str(data_dir / "brain_state.json")
    password_state.PWD_PATH = str(data_dir / "password.json")


def _weather_category(state: dict) -> str:
    """只复用今天已经记录过的心情天气，不在对话路径里联网。"""
    wt = state.get("weather_today")
    if wt and wt.get("date") == pet_state._today():
        return wt.get("category", "unknown")
    return "unknown"


def prepare_turn(text: str, user_id: str, session_key: str = "") -> dict:
    """处理一条用户消息的前半段：状态更新 + 角色上下文 + 心情语气。

    返回的 dict 包含：
      - system_prompt: 应传给模型的完整 system prompt
      - local_reply:   训练语料命中时为字符串，否则为 None
      - mood / positive / negative: 供 finalize_turn 使用
    """
    with _LOCK:
        state = pet_state._load()
        pet_state._ensure_daily_reset(state, _weather_category(state))
        pet_state._apply_time_decay(state)

        pos = pet_state._match_count(text, pet_state.POSITIVE_WORDS)
        neg = pet_state._match_count(text, pet_state.NEGATIVE_WORDS)
        favor_delta = 2 if pos > neg else (-2 if neg > pos else 1)
        new_fav = pet_state._clamp_favor(state.get("favorability", 0) + favor_delta)
        pos_event = pet_state._record_positive_event(state, text)

        neg_result = pet_state._process_negative(state, text)
        mood_delta = neg_result["mood_delta"]
        if pos > 0 and not neg_result["negative"] and not pet_state._is_locked(state):
            mood_delta += 2.0
            state["mood"] = pet_state._clamp_mood(state["mood"] + 2.0)

        today = pet_state._today()
        logs = state.setdefault("chat_logs", {})
        logs.setdefault(today, []).append({
            "time": pet_state._now(),
            "content": text,
            "favor_delta": favor_delta,
            "mood_delta": round(mood_delta, 1),
            "mood_after": round(state["mood"], 1),
        })
        state["favorability"] = new_fav
        pet_state._save(state)

        mood = state.get("mood", 55.0)
        brain = brain_state._load()
        ctx = brain_state.build_context(
            brain, text, user_id=user_id, mood=mood,
            max_tokens=pet_state.CONTEXT_MAX_TOKENS, session_key=session_key,
        )
        brain_state.add_short_term(brain, "user", text, session_key=session_key)
        brain_state.record_emotion(brain, mood, reason="对话时的心情")

        tone = pet_state._mood_tone(mood)
        system_prompt = ctx["system_prompt"] + "\n" + MOOD_TONE_PROMPTS[tone["tone"]]
        if neg_result.get("comfort_first"):
            system_prompt += "\n" + COMFORT_PROMPT

        match = pet_state._match_corpus(state, text)
        local_reply = match["item"]["response"] if match.get("matched") else None
        return {
            "text": text,
            "user_id": user_id,
            "session_key": session_key,
            "mood": mood,
            "favorability": new_fav,
            "favor_delta": favor_delta,
            "mood_delta": round(mood_delta, 1),
            "positive": pos > 0,
            "negative": neg_result,
            "tone": tone,
            "system_prompt": system_prompt,
            "local_reply": local_reply,
            "local_match": match,
            "pos_event": pos_event,
            "ctx": ctx,
        }


def finalize_turn(turn: dict, reply_text: str) -> None:
    """处理回复之后的状态：短期记忆、关系、情绪与训练计数。"""
    with _LOCK:
        brain = brain_state._load()
        brain_state.add_short_term(
            brain, "assistant", reply_text, session_key=turn.get("session_key", ""),
        )
        brain_state.update_relation(
            brain, turn["user_id"], turn["positive"] or not turn["negative"]["negative"],
        )

        state = pet_state._load()
        training = state.setdefault("training", {})
        if turn.get("local_reply") is not None:
            training["local_hits"] = int(training.get("local_hits", 0)) + 1
        else:
            training["api_calls"] = int(training.get("api_calls", 0)) + 1
        pet_state._save(state)
