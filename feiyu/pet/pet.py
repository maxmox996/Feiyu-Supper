#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DeepSeek 虚拟宠物状态管理脚本（含心情机制）。

维护数据：
  - 好感度（favorability）
  - 心情值（mood，单位 %，可为负，负值表现与 0% 一致）
  - 每日聊天记录（chat log）
  - 宠物日记（diary）

数据存储：本地 JSON 文件，默认 data/pet_state.json。
可通过环境变量 DEEPSEEK_PET_DATA 覆盖。

心情机制规则（详见 references/mood.md）：
  1. 每天首次互动时，按当天天气重置基准心情：
       晴 sunny    60~70%    多云 cloudy 50~60%
       阴/雨       40~50%    雪 snow 45~55%
       雾/霾       40~50%    雷暴 storm 35~45%   未知 55%
     再叠加「昨天正面情绪事件」带来的心情上涨（5%~20%），并锁定 1~2 小时。
  2. 充值「白饭」/ token → 心情 100%，锁定半小时。
  3. 心情分档（决定语气）：
       >=60% 活力满满（正面积极）
       30~60% 平静中性
       <30%  沉默寡言、字数少（含负值，表现同 0%）
  4. 心情降低：
       a) 用户负面话语/脏话/说宠物傻等 → -1%~-15%（含厌世/死亡字眼取 -15%）
       b) 用户讨论负面情绪 → 额外 -20%（触发「先安慰→暗示传染→变负面」回应）
          （仅当该条消息负面情绪强度达到阈值 25% 时才触发）
  5. 时间推移：每小时两次判定——半小时时 80% 概率 -3%~+2%；一小时时 -5%~+5%。

用法示例：
  python pet.py status [--weather] [--pwd 密码]  # 查看状态（隐私字段需密码）
  python pet.py reply "用户消息"           # 聊天回复：先查本地语料（0 token），未命中调 API
  python pet.py train "场景消息"           # 训练对话（消耗 1 次额度，展示当前能力）
  python pet.py train "场景消息" --teach "理想回复"  # 教学：把问答存入语料库
  python pet.py train-status              # 训练状态（额度/语料/等级/token 节省）
  python pet.py chat "用户说的话"           # 记录聊天，更新好感度+心情
  python pet.py diary "日记内容"            # 写日记
  python pet.py get-diary [n] --pwd 密码     # 读最近 n 篇日记（需密码）
  python pet.py get-chat [date] --pwd 密码   # 读聊天记录（需密码）
  python pet.py add-favor N                 # 手动增减好感度
  python pet.py set-mood N                  # 手动设置心情值
  python pet.py feed                        # 充值白饭/token，心情 100%（锁半小时）
  python pet.py weather [城市|纬度 经度]     # 获取当前天气
  python pet.py set-password "密码"          # 首次设置隐私密码
  python pet.py change-password "旧" "新"    # 修改密码
  python pet.py verify-password "密码"       # 验证密码
  python pet.py has-password                # 检查是否已设置密码

对话训练模式（详见 references/training.md）：
  - 模拟真实对话场景调教宠物，把「消息 → 理想回复」学入本地语料库
  - 训练后的聊天优先本地回复（0 token，降低 API 成本）
  - 训练总额度 100 次对话，用完即止；已学语料持续生效

所有输出均为 JSON 文本。
"""

import json
import os
import random
import sys
from datetime import datetime, date, timedelta

from .tone import mood_tone_level

# 数据文件路径
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_DATA_PATH = os.path.join(SKILL_DIR, "data", "pet_state.json")
DATA_PATH = os.environ.get("DEEPSEEK_PET_DATA", DEFAULT_DATA_PATH)

# 上下文 token 预算（第5条）：0=不限制；>0 时按优先级裁剪注入内容
CONTEXT_MAX_TOKENS = int(os.environ.get("DEEPSEEK_PET_CTX_TOKENS", "1200"))

# 好感度上限
MAX_FAVOR = 100
# 心情上限 100%
MAX_MOOD = 100.0


def _today() -> str:
    return date.today().strftime("%Y-%m-%d")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _now_ts() -> float:
    return datetime.now().timestamp()


def _load() -> dict:
    if not os.path.exists(DATA_PATH):
        return {
            "pet_name": "肥鱼",
            "favorability": 20,
            "mood": 55.0,
            "mood_day": "",               # 空值，强制首次运行做天气重置
            "mood_lock_until": None,      # 心情锁定截止时间戳（情绪加成期内不衰减）
            "created_at": _now(),
            "chat_logs": {},
            "diary": [],
            "mood_events": [],            # 心情事件流水
            "weather_today": None,        # 今日天气记录
            "last_mood_judge": None,      # 上次时间衰减判定时间戳
            "mood_judge_count": 0,        # 时间判定次数
            "training": _default_training(),
        }
    with open(DATA_PATH, "r", encoding="utf-8") as f:
        state = json.load(f)
    # 兼容旧数据文件：补齐训练字段
    if "training" not in state:
        state["training"] = _default_training()
    return state


def _default_training() -> dict:
    return {
        "quota_total": 100,      # 训练总额度（对话次数）
        "quota_used": 0,         # 已消耗训练次数
        "corpus": [],            # 训练语料库 [{trigger, response, created_at, corrected}]
        "local_hits": 0,         # 本地语料命中次数（0 token 回复）
        "api_calls": 0,          # 实际调用 DeepSeek API 次数
    }


def _save(state: dict) -> None:
    """原子写：避免崩溃/并发导致状态文件半截损坏。"""
    from .filelock_util import atomic_write_json
    atomic_write_json(DATA_PATH, state)


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _clamp_favor(n) -> int:
    return max(0, min(MAX_FAVOR, int(n)))


def _clamp_mood(n) -> float:
    return min(MAX_MOOD, float(n))  # 心情允许为负，只封顶不封底


# ---------------- 好感度等级 ----------------
def _favor_level(n: int) -> str:
    if n < 20:
        return "陌生"
    if n < 40:
        return "熟悉"
    if n < 60:
        return "亲近"
    if n < 80:
        return "亲密"
    return "挚友"


# ---------------- 心情语气分档 ----------------
# 阈值来自 deepseek_client.MOOD_TONE_LEVELS（唯一事实来源），这里只补中文文案
TONE_STYLES = {
    "energetic": ("活力满满", "正面积极、充满活力，多用感叹与鼓励"),
    "neutral": ("平静中性", "语气平静、中性客观"),
    "low": ("沉默寡言", "沉默寡言、字数明显减少、略带低落"),
}


def _mood_tone(mood: float) -> dict:
    tone = mood_tone_level(mood)
    desc, style = TONE_STYLES[tone]
    return {"tone": tone, "desc": desc, "style": style}


# ---------------- 天气 → 心情基准 ----------------
WEATHER_BASE = {
    "sunny":    (60, 70),
    "cloudy":   (50, 60),
    "overcast": (40, 50),
    "rain":     (40, 50),
    "snow":     (45, 55),
    "fog":      (40, 50),
    "storm":    (35, 45),
    "unknown":  (55, 55),
}


def _weather_base_mood(category: str) -> float:
    lo, hi = WEATHER_BASE.get(category, (55, 55))
    return float(random.randint(int(lo), int(hi)))


# ---------------- 情绪词库 ----------------
POSITIVE_WORDS = ["谢谢", "喜欢", "开心", "可爱", "棒", "爱你", "喜欢你", "夸", "好棒", "厉害", "真不错", "辛苦", "太好了", "太棒", "高兴", "快乐", "幸福", "哈哈", "赞"]
NEGATIVE_WORDS = ["讨厌", "烦", "无聊", "滚", "垃圾", "傻", "笨", "生气", "别吵", "闭嘴", "不开心", "难过", "伤心", "郁闷", "累", "焦虑", "压力", "崩溃", "绝望"]
SWEAR_WORDS = ["傻", "笨", "废物", "白痴", "蠢", "滚", "垃圾", "闭嘴", "去死"]
# 厌世/死亡/自伤类字眼 → 触发心情最大跌幅
HOPELESS_WORDS = [
    "不想活", "想死", "死了算了", "活不下去", "自杀", "结束生命", "厌世",
    "没有意义", "活着没意思", "没意思", "轻生", "去死", "死掉", "想消失",
    "不想存在", "解脱", "没意义", "绝望", "崩溃",
]


def _match_count(text: str, words: list) -> int:
    return sum(1 for w in words if w in text)


# ---------------- 昨天正面情绪事件检测 ----------------
# 记录每天用户的「正面情绪事件」及其喜悦程度，用于次日叠加。
def _record_positive_event(state: dict, text: str) -> dict:
    """检测并记录正面情绪事件，返回事件信息。"""
    pos_hits = _match_count(text, POSITIVE_WORDS)
    # 喜悦程度评分 0~100，基于正面词数量与语气强度
    if pos_hits == 0:
        return {"has_event": False}

    # 强度：正面词数量 + 感叹号/程度副词
    strength = min(10, pos_hits * 3)
    if "!" in text or "！" in text or "哈哈" in text:
        strength += 2
    # 喜悦程度映射
    joy_score = min(100, strength * 8)

    event = {
        "date": _today(),
        "time": _now(),
        "text": text,
        "joy_score": joy_score,
    }
    state.setdefault("mood_events", []).append(event)
    return {"has_event": True, "event": event, "joy_score": joy_score}


def _yesterday_positive_boost(state: dict) -> float:
    """根据昨天的正面情绪事件，计算今日心情上涨 5%~20%。"""
    yesterday = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
    events = [e for e in state.get("mood_events", []) if e.get("date") == yesterday]
    if not events:
        return 0.0
    # 取昨日最高喜悦程度
    max_joy = max(e.get("joy_score", 0) for e in events)
    # 映射到 5%~20%
    boost = 5.0 + (max_joy / 100.0) * 15.0
    return round(boost, 1)


# ---------------- 心情锁定（加成/充值期） ----------------
def _is_locked(state: dict) -> bool:
    until = state.get("mood_lock_until")
    if not until:
        return False
    if _now_ts() < float(until):
        return True
    # 已过期，清理
    state["mood_lock_until"] = None
    return False


def _set_lock(state: dict, seconds: float) -> None:
    state["mood_lock_until"] = _now_ts() + seconds


# ---------------- 每天按天气重置 ----------------
def _try_get_weather_category() -> str:
    """尝试联网获取当前天气类别；失败返回 unknown。"""
    try:
        from .weather import get_weather
        info = get_weather()
        if info.get("ok"):
            return info.get("category", "unknown")
    except Exception:
        pass
    return "unknown"


def _ensure_daily_reset(state: dict, weather_category: str = None) -> dict:
    """若跨天（或首次），按天气重置心情基准，并叠加昨日正面情绪。"""
    today = _today()
    result = {"reset": False}

    if state.get("mood_day") != today:
        # 取天气类别：优先传入值，否则尝试联网，最后降级 unknown
        if weather_category is None:
            weather_category = _try_get_weather_category()
        base = _weather_base_mood(weather_category)
        boost = _yesterday_positive_boost(state)

        state["mood_day"] = today
        state["mood"] = _clamp_mood(base + boost)
        state["weather_today"] = {
            "date": today,
            "category": weather_category,
            "base_mood": base,
            "yesterday_boost": boost,
        }
        # 若有昨日正面情绪加成，锁定 1~2 小时
        if boost > 0:
            lock_seconds = random.randint(3600, 7200)
            _set_lock(state, lock_seconds)
        result = {
            "reset": True,
            "weather_category": weather_category,
            "base_mood": base,
            "yesterday_boost": boost,
            "mood": state["mood"],
        }
    return result


# ---------------- 时间推移衰减 ----------------
def _apply_time_decay(state: dict) -> dict:
    """每小时两次判定：半小时 80%概率 -3%~+2%；一小时 -5%~+5%。"""
    if _is_locked(state):
        return {"decayed": False, "reason": "locked"}

    now = _now_ts()
    last = state.get("last_mood_judge")
    # 首次或超过半小时才判定
    if last is None or (now - float(last)) >= 1800:
        state["last_mood_judge"] = now

        # 判断是「半小时判定」还是「一小时判定」：用累积次数近似
        # 简化：记录判定次数，奇数次为半小时判定，偶数次为一小时判定
        judge_count = state.get("mood_judge_count", 0) + 1
        state["mood_judge_count"] = judge_count

        if judge_count % 2 == 1:
            # 半小时判定：80% 概率 -3%~+2%
            if random.random() < 0.8:
                delta = random.randint(-3, 2)
                state["mood"] = _clamp_mood(state["mood"] + delta)
                return {"decayed": True, "phase": "half_hour", "delta": delta, "mood": state["mood"]}
            return {"decayed": False, "phase": "half_hour", "reason": "no_change"}
        else:
            # 一小时判定：-5%~+5%
            delta = random.randint(-5, 5)
            state["mood"] = _clamp_mood(state["mood"] + delta)
            return {"decayed": True, "phase": "one_hour", "delta": delta, "mood": state["mood"]}
    return {"decayed": False, "reason": "too_soon"}


# ---------------- 负面情绪处理 ----------------
def _process_negative(state: dict, text: str) -> dict:
    """处理用户负面情绪，返回心情降低信息。"""
    result = {"negative": False, "mood_delta": 0.0, "comfort_first": False}

    # 检测厌世/死亡字眼
    hopeless = _match_count(text, HOPELESS_WORDS) > 0
    # 脏话/说宠物傻
    swear = _match_count(text, SWEAR_WORDS) > 0
    # 负面情绪词
    neg = _match_count(text, NEGATIVE_WORDS)

    if hopeless:
        result["negative"] = True
        result["mood_delta"] = -15.0
        result["reason"] = "厌世/死亡字眼"
        result["comfort_first"] = True
    elif swear:
        # 脏话/说傻，按程度 -1%~-15%
        severity = min(15, swear * 5)
        result["negative"] = True
        result["mood_delta"] = -float(severity)
        result["reason"] = "负面话语/脏话"
    elif neg > 0:
        # 用户讨论负面情绪：先安慰，再暗示传染，额外 -20%
        # 仅当负面强度达阈值（负面词占比达 25% 才生效）
        ratio = neg / max(1, len(text)) * 4  # 近似强度
        if ratio >= 0.25 or neg >= 2:
            result["negative"] = True
            result["mood_delta"] = -20.0
            result["reason"] = "用户讨论负面情绪（传染）"
            result["comfort_first"] = True
            result["contagion"] = True
        else:
            # 轻度负面，小幅 -1%~-5%
            result["negative"] = True
            result["mood_delta"] = -float(min(5, neg * 1))
            result["reason"] = "轻度负面情绪"

    if result["negative"]:
        state["mood"] = _clamp_mood(state["mood"] + result["mood_delta"])
    return result


# ---------------- 状态输出 ----------------
def _build_status(state: dict, weather_info: dict = None, authorized: bool = False) -> dict:
    today = _today()
    chats = state.get("chat_logs", {}).get(today, [])
    diary = state.get("diary", [])

    status = {
        "pet_name": state.get("pet_name", "肥鱼"),
        "today": today,
        "today_chat_count": len(chats),
        "total_diary_count": len(diary),
        "weather_today": state.get("weather_today"),
        "data_path": DATA_PATH,
    }

    if authorized:
        fav = state.get("favorability", 0)
        mood = state.get("mood", 55.0)
        tone = _mood_tone(mood)
        locked = _is_locked(state)
        status.update({
            "favorability": fav,
            "favorability_level": _favor_level(fav),
            "mood": round(mood, 1),
            "mood_tone": tone["tone"],
            "mood_tone_desc": tone["desc"],
            "mood_locked": locked,
        })
    else:
        status.update({
            "authorized": False,
            "privacy_locked": True,
            "hint": "好感度与心情属于肥鱼的隐私，需要密码才能查看。请先设置密码（set-password）并用 --pwd 验证。",
        })

    if weather_info:
        status["weather_now"] = weather_info
    return status


# ---------------- 各子命令 ----------------
def cmd_status(state: dict, with_weather: bool = False, pwd: str = None) -> None:
    # 先做每日重置与时间衰减
    _ensure_daily_reset(state)
    _apply_time_decay(state)
    _save(state)

    weather_info = None
    if with_weather:
        from .weather import get_weather
        weather_info = get_weather()
        # 若今天还没记录天气，补记
        if weather_info.get("ok"):
            _ensure_daily_reset(state, weather_info.get("category"))
            state["weather_today"] = {
                "date": _today(),
                "category": weather_info.get("category"),
                "weather": weather_info.get("weather"),
                "base_mood": state["weather_today"]["base_mood"] if state.get("weather_today") else None,
            }
            _save(state)

    # 密码鉴权
    from .password import has_password, verify_password
    authorized = False
    if not has_password():
        status = _build_status(state, weather_info, authorized=False)
        status["need_password_setup"] = True
        status["hint"] = "尚未设置隐私密码。请运行 set-password \"你的密码\" 来保护肥鱼的隐私（好感度/心情/聊天记录/日记）。"
        _out(status)
        return
    if pwd is not None and verify_password(pwd):
        authorized = True
    elif pwd is not None:
        _out({"error": "密码错误，无法查看肥鱼的隐私。", "authorized": False})
        return

    status = _build_status(state, weather_info, authorized=authorized)

    # 角色大脑摘要（同样受密码保护）
    if authorized:
        from .brain import _load as brain_load
        brain = brain_load()
        status["brain"] = {
            "identity": brain["identity"]["name"],
            "personality_traits": sorted(
                brain["personality"]["traits"].items(),
                key=lambda x: x[1], reverse=True
            )[:3],
            "memory_count": len(brain["memory"]["long_term"]),
            "relationships": {
                uid: rel["relation_label"]
                for uid, rel in brain["relationships"].items()
            },
            "growth_level": brain["growth"]["level"],
            "insights_count": len(brain["growth"]["insights"]),
        }

    _out(status)


def cmd_chat(state: dict, text: str) -> None:
    # 先做每日重置（用未知天气先，若已有今日天气则沿用）
    wt = state.get("weather_today")
    cat = wt.get("category") if wt and wt.get("date") == _today() else None
    _ensure_daily_reset(state, cat)
    _apply_time_decay(state)

    # 好感度
    pos = _match_count(text, POSITIVE_WORDS)
    neg = _match_count(text, NEGATIVE_WORDS)
    if pos > neg:
        favor_delta = 2
    elif neg > pos:
        favor_delta = -2
    else:
        favor_delta = 1
    new_fav = _clamp_favor(state.get("favorability", 0) + favor_delta)

    # 记录正面情绪事件
    pos_event = _record_positive_event(state, text)

    # 心情：负面处理（降低）
    neg_result = _process_negative(state, text)
    mood_delta = neg_result["mood_delta"]

    # 心情：若为正面且未锁定时小幅回升
    if pos > 0 and not neg_result["negative"]:
        if not _is_locked(state):
            mood_delta += 2.0
            state["mood"] = _clamp_mood(state["mood"] + 2.0)

    # 记录聊天
    today = _today()
    logs = state.setdefault("chat_logs", {})
    logs.setdefault(today, []).append({
        "time": _now(),
        "content": text,
        "favor_delta": favor_delta,
        "mood_delta": round(mood_delta, 1),
        "mood_after": round(state["mood"], 1),
    })

    state["favorability"] = new_fav
    _save(state)

    tone = _mood_tone(state["mood"])
    _out({
        "ok": True,
        "favor_delta": favor_delta,
        "favorability": new_fav,
        "favor_level": _favor_level(new_fav),
        "mood_delta": round(mood_delta, 1),
        "mood": round(state["mood"], 1),
        "mood_tone": tone["tone"],
        "mood_tone_desc": tone["desc"],
        "positive_event": pos_event.get("has_event", False),
        "negative": neg_result,
        "today_chat_count": len(logs[today]),
    })


def cmd_feed(state: dict) -> None:
    """充值白饭/token → 心情 100%，锁半小时。"""
    _ensure_daily_reset(state)
    state["mood"] = 100.0
    _set_lock(state, 1800)  # 30 分钟
    state.setdefault("mood_events", []).append({
        "date": _today(),
        "time": _now(),
        "type": "feed",
        "text": "充值白饭/token",
        "mood": 100.0,
    })
    _save(state)
    _out({
        "ok": True,
        "mood": 100.0,
        "mood_tone": "energetic",
        "mood_tone_desc": "活力满满",
        "locked_minutes": 30,
    })


def cmd_diary(state: dict, content: str) -> None:
    _ensure_daily_reset(state)
    entry = {
        "date": _today(),
        "time": _now(),
        "content": content,
        "favorability_at_write": state.get("favorability", 0),
        "mood_at_write": round(state.get("mood", 55.0), 1),
    }
    state.setdefault("diary", []).append(entry)
    _save(state)
    _out({"ok": True, "entry": entry, "total_diary_count": len(state["diary"])})


def cmd_get_diary(state: dict, n: int, pwd: str = None) -> None:
    from .password import has_password, verify_password
    if not has_password():
        _out({"error": "尚未设置隐私密码。请先运行 set-password 设置。", "need_password_setup": True})
        return
    if pwd is None or not verify_password(pwd):
        _out({"error": "需要正确密码才能查看肥鱼的日记。请使用 --pwd 参数。", "authorized": False})
        return
    diary = state.get("diary", [])
    items = diary[-n:] if n > 0 else diary
    _out({"count": len(items), "diary": items})


def cmd_get_chat(state: dict, day: str, pwd: str = None) -> None:
    from .password import has_password, verify_password
    if not has_password():
        _out({"error": "尚未设置隐私密码。请先运行 set-password 设置。", "need_password_setup": True})
        return
    if pwd is None or not verify_password(pwd):
        _out({"error": "需要正确密码才能查看聊天记录。请使用 --pwd 参数。", "authorized": False})
        return
    chats = state.get("chat_logs", {}).get(day, [])
    _out({"date": day, "count": len(chats), "chats": chats})


def cmd_add_favor(state: dict, n: int) -> None:
    new_fav = _clamp_favor(state.get("favorability", 0) + n)
    state["favorability"] = new_fav
    _save(state)
    _out({"ok": True, "favorability": new_fav, "level": _favor_level(new_fav)})


def cmd_set_mood(state: dict, n: float) -> None:
    state["mood"] = _clamp_mood(n)
    _save(state)
    tone = _mood_tone(state["mood"])
    _out({"ok": True, "mood": round(state["mood"], 1), "mood_tone": tone["tone"], "mood_tone_desc": tone["desc"]})


# ---------------- 对话训练模式 ----------------
# 训练 = 模拟真实对话场景调教宠物：用户给出「消息 + 理想回复」，存入本地语料库。
# 训练后的聊天先查语料库（命中 → 本地回复，0 token），未命中才调 DeepSeek API。
# 训练总额度 100 次对话，用完即止；正常聊天不受影响。

# 每次本地命中估算节省的 token（约 400 输入 + 300 输出）
TOKENS_SAVED_PER_LOCAL_HIT = 700

# 训练等级（按已学语料条数）
TRAIN_LEVELS = [
    (10, "学徒"),    # <10
    (25, "入门"),    # 10-24
    (50, "熟练"),    # 25-49
    (80, "精通"),    # 50-79
    (999, "大师"),   # >=80
]


def _train_level(corpus_count: int) -> str:
    for threshold, name in TRAIN_LEVELS:
        if corpus_count < threshold:
            return name
    return TRAIN_LEVELS[-1][1]


def _bigrams(s: str) -> set:
    s = "".join(c for c in s if not c.isspace())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i+2] for i in range(len(s) - 1)}


def _match_score(trigger: str, text: str) -> float:
    """触发语与用户消息的字符二元组重叠度（0~1）。"""
    a, b = _bigrams(trigger), _bigrams(text)
    if not a or not b:
        return 0.0
    return len(a & b) / max(len(a), len(b))


MATCH_THRESHOLD = 0.5  # 重叠度超过 0.5 视为命中


def _match_corpus(state: dict, text: str) -> dict:
    """在训练语料库中找与 text 最匹配的条目。"""
    best, best_score = None, 0.0
    for item in state.get("training", {}).get("corpus", []):
        score = _match_score(item.get("trigger", ""), text)
        if score > best_score:
            best, best_score = item, score
    if best and best_score >= MATCH_THRESHOLD:
        return {"matched": True, "item": best, "score": round(best_score, 3)}
    return {"matched": False, "best_score": round(best_score, 3)}


def _train_quota_left(state: dict) -> int:
    t = state.get("training", {})
    return max(0, int(t.get("quota_total", 100)) - int(t.get("quota_used", 0)))


def cmd_train(state: dict, text: str, teach: str = None, correct: bool = False) -> None:
    """训练对话：模拟真实场景。可选 --teach 提供理想回复（教学/调教）。"""
    _ensure_daily_reset(state)
    _apply_time_decay(state)

    quota_left = _train_quota_left(state)
    if quota_left <= 0:
        _out({
            "ok": False,
            "error": f"训练额度已用完（{state['training']['quota_total']} 次）。",
            "hint": "训练功能已关闭，但肥鱼仍可正常聊天（会继续使用已学到的语料）。",
            "quota_used": state["training"]["quota_used"],
        })
        return

    # 展示当前能力：语料库是否已有应对
    match = _match_corpus(state, text)

    # 消耗一次训练额度
    state["training"]["quota_used"] += 1

    result = {
        "ok": True,
        "mode": "training",
        "scenario": text,
        "quota_used": state["training"]["quota_used"],
        "quota_left": quota_left - 1,
        "current_ability": match,
    }

    if teach is not None:
        # 教学：存入/更新语料库
        corpus = state["training"]["corpus"]
        existing = None
        if match.get("matched") and match["item"].get("trigger") == text:
            existing = match["item"]
        if existing:
            # 调教：覆盖旧回复
            old = existing.get("response")
            existing["response"] = teach
            existing["corrected"] = True
            existing["updated_at"] = _now()
            result["taught"] = {"action": "corrected", "old_response": old, "new_response": teach}
        else:
            entry = {
                "trigger": text,
                "response": teach,
                "created_at": _now(),
                "corrected": False,
            }
            corpus.append(entry)
            result["taught"] = {"action": "learned", "response": teach}
        result["corpus_size"] = len(corpus)
        result["train_level"] = _train_level(len(corpus))

    _save(state)
    _out(result)


def cmd_train_status(state: dict) -> None:
    """训练状态：剩余额度、语料数、等级、token 节省估算。"""
    t = state.get("training", {})
    corpus = t.get("corpus", [])
    local_hits = t.get("local_hits", 0)
    api_calls = t.get("api_calls", 0)
    total = local_hits + api_calls
    hit_rate = round(local_hits / total * 100, 1) if total else 0.0
    _out({
        "quota_total": t.get("quota_total", 100),
        "quota_used": t.get("quota_used", 0),
        "quota_left": _train_quota_left(state),
        "corpus_size": len(corpus),
        "train_level": _train_level(len(corpus)),
        "local_hits": local_hits,
        "api_calls": api_calls,
        "local_hit_rate": hit_rate,
        "estimated_tokens_saved": local_hits * TOKENS_SAVED_PER_LOCAL_HIT,
        "note": "训练额度用完后不能继续调教，但已学语料持续生效（命中即本地回复，0 token）。",
    })


def cmd_reply(state: dict, text: str, user_id: str = "default") -> None:
    """聊天回复路由（接入角色大脑）：先查本地语料，未命中调 API，全程维护连续性。"""
    _ensure_daily_reset(state)
    _apply_time_decay(state)
    t = state["training"]
    mood = state.get("mood", 55.0)

    # 接入角色大脑
    from .brain import _load as brain_load, _save as brain_save, \
        build_context, add_short_term, update_relation, record_emotion, identify_user
    brain = brain_load()
    neg_result = _process_negative(state, text)
    positive = _match_count(text, POSITIVE_WORDS) > 0

    # 身份识别（第4条）：若未显式指定用户，尝试从自称/线索识别是不是已知的人
    identity_info = None
    if user_id == "default":
        idr = identify_user(brain, text, threshold=0.7)
        if idr["matched"] and idr["matched"]["method"] == "auto":
            user_id = idr["matched"]["user_id"]
            identity_info = idr["matched"]

    # 上下文构建：带 token 预算（第5条），避免 prompt 过长
    ctx = build_context(brain, text, user_id=user_id, mood=mood,
                        max_tokens=CONTEXT_MAX_TOKENS)

    # 写入短期记忆与情绪历史（交互即沉淀）
    add_short_term(brain, "user", text)
    record_emotion(brain, mood, reason="对话时的心情")

    match = _match_corpus(state, text)
    if match.get("matched"):
        # 本地回复：0 token
        t["local_hits"] += 1
        reply_text = match["item"].get("response", "")
        tone = _mood_tone(mood)
        add_short_term(brain, "assistant", reply_text)
        update_relation(brain, user_id, positive or not neg_result["negative"])
        brain = brain_load()
        _save(state)
        _out({
            "ok": True,
            "source": "local",
            "reply": reply_text,
            "match_score": match.get("score"),
            "mood_tone": tone["tone"],
            "tokens_cost": 0,
            "local_hits": t["local_hits"],
            "estimated_tokens_saved": t["local_hits"] * TOKENS_SAVED_PER_LOCAL_HIT,
            "continuity": True,
            "identified_user": identity_info,
            "token_budget": ctx["token_budget"],
            "relation": brain["relationships"].get(user_id, {}).get("relation_label"),
        })
        return

    # 未命中：调 DeepSeek API（或降级）——注入完整角色上下文
    t["api_calls"] += 1
    _save(state)

    from .deepseek_client import chat as ds_chat
    comfort = bool(neg_result.get("comfort_first"))
    result = ds_chat(text, mood=mood, comfort=comfort,
                     context_prompt=ctx["system_prompt"])
    if result.get("ok"):
        add_short_term(brain, "assistant", result["reply"])
        update_relation(brain, user_id, positive or not neg_result["negative"])
        brain = brain_load()
        result["source"] = "api"
        result["tokens_cost"] = "约 400 in + 300 out"
        result["continuity"] = True
        result["context_injected"] = ctx["injected"]
        result["identified_user"] = identity_info
        result["token_budget"] = ctx["token_budget"]
        result["relation"] = brain["relationships"].get(user_id, {}).get("relation_label")
        result["hint"] = "回复已注入角色大脑的连续上下文。可用 train --teach 教肥鱼本地回复以降低成本。"
    else:
        # 降级也要更新关系（用户确实互动了）与短期记忆
        add_short_term(brain, "assistant", "（肥鱼还没学会怎么回应这个场景，主人教教我吧）")
        update_relation(brain, user_id, positive or not neg_result["negative"])
        brain = brain_load()
        result["source"] = "fallback"
        result["continuity"] = True
        result["identified_user"] = identity_info
        result["token_budget"] = ctx["token_budget"]
        result["relation"] = brain["relationships"].get(user_id, {}).get("relation_label")
        result["hint"] = "未配置 API Key。可用 train --teach 教肥鱼本地回复。"
    _out(result)


def cmd_weather(args: list) -> None:
    from .weather import get_weather, parse_location
    _out(get_weather(**parse_location(args)))


def _parse_pwd(args: list) -> str:
    """从参数中提取 --pwd 值。"""
    for i, a in enumerate(args):
        if a == "--pwd" and i + 1 < len(args):
            return args[i + 1]
    return None


def _parse_flag_value(args: list, flag: str) -> str:
    """从参数中提取 --xxx 值。"""
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
    return None


def _positional(args: list, start: int = 1) -> list:
    """提取位置参数（跳过 flag 及其值）。"""
    flags_with_value = {"--pwd", "--teach", "--mood", "--user"}
    result = []
    i = start
    while i < len(args):
        a = args[i]
        if a in flags_with_value:
            i += 2
            continue
        if a.startswith("--"):
            i += 1
            continue
        result.append(a)
        i += 1
    return result


def _main_unlocked() -> None:
    args = sys.argv[1:]
    if not args:
        _out({"error": "缺少子命令。可用：status / chat / reply / train / train-status / diary / get-diary / get-chat / add-favor / set-mood / feed / weather / set-password / change-password / verify-password / has-password"})
        sys.exit(1)

    cmd = args[0]

    # 密码类命令：无需加载 state
    if cmd in ("set-password", "change-password", "verify-password", "has-password"):
        from .password import (
            set_password, change_password, verify_password, has_password,
        )
        if cmd == "set-password":
            if len(args) < 2:
                _out({"error": "用法：set-password \"你的密码\""})
                sys.exit(1)
            _out(set_password(" ".join(args[1:])))
        elif cmd == "change-password":
            if len(args) < 3:
                _out({"error": "用法：change-password \"旧密码\" \"新密码\""})
                sys.exit(1)
            _out(change_password(args[1], args[2]))
        elif cmd == "verify-password":
            if len(args) < 2:
                _out({"error": "用法：verify-password \"密码\""})
                sys.exit(1)
            ok = verify_password(" ".join(args[1:]))
            _out({"ok": ok, "correct": ok})
        elif cmd == "has-password":
            _out({"has_password": has_password()})
        return

    state = _load()

    if cmd == "status":
        cmd_status(state, with_weather=("--weather" in args), pwd=_parse_pwd(args))
    elif cmd == "reply":
        pos = _positional(args)
        uid = _parse_flag_value(args, "--user") or "default"
        if not pos:
            _out({"error": "reply 需要提供用户消息"})
            sys.exit(1)
        cmd_reply(state, " ".join(pos), user_id=uid)
    elif cmd == "train":
        pos = _positional(args)
        teach = _parse_flag_value(args, "--teach")
        if not pos:
            _out({"error": "train 需要提供场景消息。用法：train \"用户消息\" [--teach \"理想回复\"]"})
            sys.exit(1)
        if teach is None and "--teach" in args:
            _out({"error": "--teach 需要提供理想回复内容"})
            sys.exit(1)
        cmd_train(state, " ".join(pos), teach=teach)
    elif cmd == "train-status":
        cmd_train_status(state)
    elif cmd == "chat":
        if len(args) < 2:
            _out({"error": "chat 需要提供聊天内容"})
            sys.exit(1)
        cmd_chat(state, " ".join(args[1:]))
    elif cmd == "diary":
        if len(args) < 2:
            _out({"error": "diary 需要提供日记内容"})
            sys.exit(1)
        cmd_diary(state, " ".join(args[1:]))
    elif cmd == "get-diary":
        n = int(args[1]) if len(args) > 1 and args[1].isdigit() else 5
        cmd_get_diary(state, n, pwd=_parse_pwd(args))
    elif cmd == "get-chat":
        day = args[1] if len(args) > 1 and not args[1].startswith("--") else _today()
        cmd_get_chat(state, day, pwd=_parse_pwd(args))
    elif cmd == "add-favor":
        if len(args) < 2:
            _out({"error": "add-favor 需要提供一个整数"})
            sys.exit(1)
        try:
            n = int(args[1])
        except ValueError:
            _out({"error": "add-favor 参数必须是整数"})
            sys.exit(1)
        cmd_add_favor(state, n)
    elif cmd == "set-mood":
        if len(args) < 2:
            _out({"error": "set-mood 需要提供一个数值"})
            sys.exit(1)
        try:
            n = float(args[1])
        except ValueError:
            _out({"error": "set-mood 参数必须是数值"})
            sys.exit(1)
        cmd_set_mood(state, n)
    elif cmd == "feed":
        cmd_feed(state)
    elif cmd == "weather":
        cmd_weather(args[1:])
    else:
        _out({"error": f"未知子命令：{cmd}"})
        sys.exit(1)


def main() -> None:
    """
    入口：对写操作加跨进程文件锁，避免并发调用时「读-改-写」互相覆盖（第6条）。
    读类命令（status/get-chat 等）也加锁，保证读到的是一致快照。
    """
    from .filelock_util import cross_process_lock
    try:
        with cross_process_lock(DATA_PATH, timeout=15):
            _main_unlocked()
    except TimeoutError as e:
        _out({"error": str(e), "hint": "另一个肥鱼进程正在写入，请稍后重试。"})
        sys.exit(1)


if __name__ == "__main__":
    main()
