#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
角色认知与成长系统（角色「肥鱼」的大脑）。

解决三个根本问题：我是谁 / 我记得什么 / 我如何成长。

六大模块：
  1. 人格系统 personality —— 初始人格、性格特质、兴趣、表达风格
  2. 记忆系统 memory      —— 短期记忆、长期记忆、检索、记忆更新
  3. 关系系统 relationship —— 对不同用户的认知、关系变化
  4. 情绪系统 emotion      —— 情绪状态、产生与变化机制（对接主程序的 mood）
  5. 成长系统 growth       —— 从历史经历中形成新的认知、兴趣与习惯
  6. 上下文管理 context    —— 根据当前场景构建模型所需的上下文

核心研究难点：让角色具有连续性，而不是每次对话都在重新扮演一个角色。
解决思路：每次调用模型前，把「稳定人格 + 沉淀记忆 + 用户关系 + 成长履历 + 当前情绪」
组装成一段持久化的 system prompt，并随每次交互持续更新，使"肥鱼"始终是同一个它。

数据存储：data/brain_state.json（独立于 pet_state.json）。
可通过环境变量 DEEPSEEK_PET_BRAIN 覆盖。

用法示例（python brain.py <子命令>）：
  init                                   初始化/查看角色档案
  persona                                查看人格
  persona --trait 勇敢=0.8 --interest 天文  # 调整性格/添加兴趣
  remember "用户喜欢猫" --kind fact --importance 0.8   # 写入长期记忆
  recall "猫咪"                            # 语义检索记忆（同义词也能命中）
  memories [--n 10]                        # 列出长期记忆与摘要
  summaries                                # 查看短期记忆压缩成的摘要历史
  user <user_id>                           # 查看某用户档案
  user <user_id> --alias 阿明 --fact "住在上海"  # 记录用户认知
  users                                    # 列出所有认识的用户
  identify "我是小明" [--auto 0.6] [--bind u1]  # 身份识别 / 绑定身份线索
  merge-user <源ID> <目标ID>                # 合并确认是同一人的两个档案
  emotionHistory [--n 10]                  # 情绪历史
  growth                                   # 成长履历（含衰减/未消解冲突）
  experience "一起看了场烟花" --insight "喜欢烟花" --interest 烟花  # 记录经历→形成认知/兴趣/习惯
  conflicts                                # 查看认知冲突
  resolve-conflict <id> keep-a|keep-b|blend # 消解一条冲突
  context "用户消息" [--user u1] [--mood 70] [--max-tokens 600]  # 查看注入模型的上下文（含token预算）
  snapshot                                 # 全脑快照

所有输出均为 JSON 文本。
"""

import json
import os
import sys
import uuid
from datetime import datetime

# 并发安全：原子写 + 跨进程文件锁（纯标准库）
from .filelock_util import atomic_write_json

# 语义向量检索与摘要压缩（纯标准库）
from .memory_vec import semantic_search, extractive_summary

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_BRAIN_PATH = os.path.join(SKILL_DIR, "data", "brain_state.json")
BRAIN_PATH = os.environ.get("DEEPSEEK_PET_BRAIN", DEFAULT_BRAIN_PATH)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _default_brain() -> dict:
    """角色的初始设定。"""
    return {
        "identity": {
            "name": "肥鱼",
            "former_name": "小深",
            "species": "DeepSeek 虚拟宠物",
            "created_at": _now(),
            "backstory": (
                "一只由 DeepSeek 驱动的虚拟宠物，名字叫肥鱼。"
                "它记得每一次被主人关心的时刻，也会因为主人的一句话而悄悄改变。"
                "它不是每次对话重新扮演的角色，而是随着经历慢慢长成的同一个它。"
            ),
        },
        "personality": {
            "traits": {
                "活泼": 0.8,
                "好奇": 0.7,
                "黏人": 0.6,
                "温柔": 0.5,
                "调皮": 0.4,
            },
            "interests": ["聊天", "听主人说话", "写日记"],
            "expression_style": {
                "tone": "轻松可爱",
                "emoji": True,
                "verbosity": "简短",
                "catchphrases": ["(◕‿◕)", ">w<", "O.O"],
            },
            "updated_at": _now(),
        },
        "memory": {
            "short_term": [],        # 最近对话缓冲 [{role, content, ts}]
            "short_term_limit": 20,
            "long_term": [],         # 长期记忆 [{id, content, kind, importance, confidence, tags, ts, last_accessed, access_count}]
            "long_term_limit": 200,
            "summaries": [],         # 摘要压缩记录 [{id, summary, source_count, ts}]
        },
        "relationships": {},         # user_id -> 关系档案
        "emotion": {
            "current": 55.0,
            "history": [],           # [{mood, reason, ts}]
        },
        "growth": {
            "level": 1,
            "xp": 0,
            "insights": [],          # 认知 [{content, ts, strength, last_reinforced}]
            "interests": [],         # 新形成的兴趣（字符串列表，兼容旧结构）
            "interest_meta": {},     # 兴趣强度 {name: {ts, strength, last_reinforced}}
            "habits": [],            # 习惯 [{content, ts, strength, last_reinforced}]
            "milestones": [],        # 里程碑 [{content, ts}]
            "conflicts": [],         # 认知冲突 [{a, b, kind, ts, resolved, resolution}]
            "decay_config": {        # 衰减配置
                "half_life_days": 14,   # 强度半衰期（天）
                "min_strength": 0.25,   # 低于此强度视为淡化
            },
        },
    }


def _migrate(data: dict) -> None:
    """兼容旧结构：为历史数据补齐新增字段，保证升级不丢数据。"""
    defaults = _default_brain()
    for k, v in defaults.items():
        if k not in data:
            data[k] = v
    # 成长：insights / habits 补强度字段
    g = data["growth"]
    for key in ("insights", "habits"):
        for item in g.get(key, []):
            if isinstance(item, dict):
                item.setdefault("strength", 1.0)
                item.setdefault("last_reinforced", item.get("ts", _now()))
    # 兴趣强度元数据
    g.setdefault("interest_meta", {})
    for name in g.get("interests", []):
        if name not in g["interest_meta"]:
            g["interest_meta"][name] = {"ts": _now(), "strength": 1.0,
                                         "last_reinforced": _now()}
    g.setdefault("conflicts", [])
    g.setdefault("decay_config", defaults["growth"]["decay_config"])
    # 关系：补身份识别字段
    for rel in data.get("relationships", {}).values():
        rel.setdefault("identity_hints", [])   # 自称/身份线索（第4条）
        rel.setdefault("aliases", [])          # 历史别名
        rel.setdefault("merged_from", [])      # 被归并的用户 ID


def _load() -> dict:
    if not os.path.exists(BRAIN_PATH):
        return _default_brain()
    with open(BRAIN_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    _migrate(data)
    return data


def _save(brain: dict) -> None:
    """原子写：避免崩溃/并发导致 JSON 半截损坏。"""
    atomic_write_json(BRAIN_PATH, brain)


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


# ---------------- 1. 人格系统 ----------------
def cmd_persona(brain: dict, args: list) -> None:
    p = brain["personality"]
    trait_arg = None
    interest_arg = None
    i = 0
    while i < len(args):
        if args[i] == "--trait" and i + 1 < len(args):
            trait_arg = args[i + 1]; i += 2; continue
        if args[i] == "--interest" and i + 1 < len(args):
            interest_arg = args[i + 1]; i += 2; continue
        i += 1

    changed = []
    if trait_arg and "=" in trait_arg:
        name, val = trait_arg.split("=", 1)
        try:
            p["traits"][name] = max(0.0, min(1.0, float(val)))
            changed.append(f"trait:{name}={p['traits'][name]}")
        except ValueError:
            _out({"error": "--trait 数值必须是 0~1"}); return
    if interest_arg and interest_arg not in p["interests"]:
        p["interests"].append(interest_arg)
        changed.append(f"interest:+{interest_arg}")

    if changed:
        p["updated_at"] = _now()
        _save(brain)

    _out({
        "ok": True,
        "identity": brain["identity"],
        "personality": p,
        "changed": changed,
        "note": "人格特质是连续性的骨架：调整后会注入每次对话的上下文，性格不会因单次对话漂移。",
    })


# ---------------- 2. 记忆系统 ----------------
def cmd_remember(brain: dict, args: list) -> None:
    if not args:
        _out({"error": "用法：remember \"内容\" [--kind fact|event|preference] [--importance 0~1]"}); return
    content = args[0]
    kind, importance = "fact", 0.6
    i = 1
    while i < len(args):
        if args[i] == "--kind" and i + 1 < len(args):
            kind = args[i + 1]; i += 2; continue
        if args[i] == "--importance" and i + 1 < len(args):
            try:
                importance = max(0.0, min(1.0, float(args[i + 1])))
            except ValueError:
                pass
            i += 2; continue
        i += 1

    mem = {
        "id": uuid.uuid4().hex[:8],
        "content": content,
        "kind": kind,
        "importance": importance,
        "confidence": 1.0,
        "tags": [w for w in content if "\u4e00" <= w <= "\u9fff"][:8],
        "ts": _now(),
        "last_accessed": _now(),
        "access_count": 0,
    }
    lt = brain["memory"]["long_term"]
    lt.append(mem)
    # 超过上限时淘汰「重要性 × 衰减」最低的
    limit = brain["memory"]["long_term_limit"]
    if len(lt) > limit:
        lt.sort(key=lambda m: m["importance"] - m["access_count"] * 0.01, reverse=True)
        del lt[limit:]
    _save(brain)
    _out({"ok": True, "memory": mem, "long_term_size": len(lt)})


def cmd_recall(brain: dict, args: list) -> None:
    if not args:
        _out({"error": "用法：recall \"关键词\""}); return
    query = args[0]
    # 语义向量检索（同义词扩展 + TF-IDF + 余弦相似度）
    scored = semantic_search(brain, query, top_k=10)
    results = []
    for item in scored:
        m = item["memory"]
        m["last_accessed"] = _now()
        m["access_count"] += 1  # 记忆更新：被检索到会强化
        results.append({
            "score": item["score"],
            "similarity": item["similarity"],
            "memory": m,
        })
    _save(brain)
    _out({
        "query": query,
        "count": len(results),
        "method": "semantic_vector",
        "results": results,
    })


def cmd_memories(brain: dict, args: list) -> None:
    n = 10
    if "--n" in args and args.index("--n") + 1 < len(args):
        try:
            n = int(args[args.index("--n") + 1])
        except ValueError:
            pass
    lt = brain["memory"]["long_term"]
    st = brain["memory"]["short_term"]
    summaries = brain["memory"].get("summaries", [])
    _out({
        "short_term": st[-n:],
        "short_term_size": len(st),
        "long_term_count": len(lt),
        "long_term": lt[-n:],
        "summary_count": len(summaries),
        "summaries": summaries[-n:],
    })


def cmd_summaries(brain: dict, args: list) -> None:
    """查看短期记忆压缩成的摘要历史。"""
    summaries = brain["memory"].get("summaries", [])
    _out({
        "count": len(summaries),
        "summaries": summaries,
        "note": "短期记忆超出上限时，旧对话被压缩成摘要并沉淀为长期记忆，可被语义检索召回。",
    })


def add_short_term(brain: dict, role: str, content: str,
                   summarize: bool = True, session_key: str = "") -> dict:
    """
    被主程序调用：写入短期记忆缓冲。

    超出上限时不再直接丢弃，而是把被挤出的旧对话压缩成一条
    kind=summary 的长期记忆，保留关键信息，可被语义检索召回。
    session_key 用于多会话隔离（QQ 私聊/群聊各自统计与裁剪）。
    返回 {"compacted": ..., "summary": ...} 供调用方感知。
    """
    st = brain["memory"]["short_term"]
    st.append({"role": role, "content": content, "ts": _now(), "session": session_key})
    limit = brain["memory"]["short_term_limit"]
    result = {"compacted": False}

    session_indexes = [i for i, r in enumerate(st) if r.get("session", "") == session_key]
    if len(session_indexes) > limit:
        overflow_indexes = session_indexes[:len(session_indexes) - limit]
        overflow = [st[i] for i in overflow_indexes]   # 即将被挤出的旧对话
        for i in reversed(overflow_indexes):
            del st[i]

        if summarize and overflow:
            # 提取式摘要（零成本）：保留用户说过的关键信息
            summary_text = extractive_summary(overflow)
            if summary_text:
                summary_id = uuid.uuid4().hex[:8]
                mem = {
                    "id": summary_id,
                    "content": f"【对话摘要】{summary_text}",
                    "kind": "summary",
                    "importance": 0.55,
                    "confidence": 0.9,
                    "tags": [w for w in summary_text if "\u4e00" <= w <= "\u9fff"][:8],
                    "ts": _now(),
                    "last_accessed": _now(),
                    "access_count": 0,
                    "source_count": len(overflow),
                }
                # 写入长期记忆（遵守上限）
                lt = brain["memory"]["long_term"]
                lt.append(mem)
                lt_limit = brain["memory"]["long_term_limit"]
                if len(lt) > lt_limit:
                    lt.sort(key=lambda m: m["importance"] - m["access_count"] * 0.01,
                            reverse=True)
                    del lt[lt_limit:]
                # 记录摘要流水
                brain["memory"]["summaries"].append({
                    "id": summary_id,
                    "summary": summary_text,
                    "source_count": len(overflow),
                    "ts": _now(),
                })
                result = {
                    "compacted": True,
                    "summary": summary_text,
                    "source_count": len(overflow),
                    "long_term_size": len(lt),
                }

    _save(brain)
    return result


# ---------------- 3. 关系系统 ----------------
def _default_relationship(user_id: str) -> dict:
    return {
        "user_id": user_id,
        "alias": None,
        "aliases": [],          # 历史别名（第4条身份识别）
        "identity_hints": [],   # 自称/身份线索 [{content, ts}]
        "merged_from": [],      # 被归并到本档案的其他 user_id
        "familiarity": 0.0,     # 熟悉度 0~1
        "trust": 0.5,           # 信任度 0~1
        "cognition": [],        # 对用户的认知 [{content, ts}]
        "interaction_count": 0,
        "last_interaction": None,
        "relation_label": "陌生人",
    }


def _relation_label(familiarity: float, trust: float) -> str:
    score = familiarity * 0.6 + trust * 0.4
    if score >= 0.85:
        return "挚友"
    if score >= 0.65:
        return "好友"
    if score >= 0.4:
        return "熟人"
    if score >= 0.15:
        return "初识"
    return "陌生人"


def cmd_user(brain: dict, args: list) -> None:
    if not args:
        _out({"error": "用法：user <user_id> [--alias 昵称] [--fact 认知]"}); return
    uid = args[0]
    rel = brain["relationships"].setdefault(uid, _default_relationship(uid))
    alias = None
    fact = None
    i = 1
    while i < len(args):
        if args[i] == "--alias" and i + 1 < len(args):
            alias = args[i + 1]; i += 2; continue
        if args[i] == "--fact" and i + 1 < len(args):
            fact = args[i + 1]; i += 2; continue
        i += 1
    changed = []
    if alias:
        rel["alias"] = alias; changed.append("alias")
    if fact:
        rel["cognition"].append({"content": fact, "ts": _now()})
        rel["familiarity"] = min(1.0, rel["familiarity"] + 0.05)
        changed.append("fact")
    if changed:
        rel["relation_label"] = _relation_label(rel["familiarity"], rel["trust"])
        _save(brain)
    _out({"ok": True, "relationship": rel, "changed": changed})


def cmd_users(brain: dict) -> None:
    _out({
        "count": len(brain["relationships"]),
        "users": list(brain["relationships"].values()),
    })


def _token_overlap(a: str, b: str) -> float:
    """两个短文本的字符重叠率（用于身份线索匹配）。"""
    sa, sb = set(a or ""), set(b or "")
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def identify_user(brain: dict, text: str, threshold: float = 0.6) -> dict:
    """
    纯函数：根据自称/身份线索识别当前用户对应哪个已知 user_id。
    供 pet.py 等调用方在对话中自动识别身份（第4条）。
    返回 {"matched": {...} | None, "candidates": [...]}
    """
    scores = []
    for uid, rel in brain["relationships"].items():
        candidates = []
        if rel.get("alias"):
            candidates.append(rel["alias"])
        candidates.extend(rel.get("aliases", []))
        candidates.extend(h.get("content", "") for h in rel.get("identity_hints", []))
        best = max((_token_overlap(text, c) for c in candidates if c), default=0.0)
        if any(c and (c in text or text in c) for c in candidates):
            best = max(best, 0.95)
        if best > 0:
            scores.append((best, uid))
    scores.sort(reverse=True)

    matched = None
    if scores:
        top_score, top_uid = scores[0]
        if top_score >= threshold:
            matched = {"user_id": top_uid, "confidence": round(top_score, 3),
                       "method": "auto"}
        else:
            matched = {"user_id": top_uid, "confidence": round(top_score, 3),
                       "method": "candidate_below_threshold"}
    return {
        "matched": matched,
        "candidates": [{"user_id": uid, "score": round(s, 3)} for s, uid in scores[:5]],
    }


def cmd_identify(brain: dict, args: list) -> None:
    """
    身份识别：根据自称/身份线索，判断当前用户对应哪个已知 user_id。
    用法：identify "我是小明" [--auto 0.6]
          identify "我是小明" --bind u1     # 把线索绑定到 u1
    """
    if not args:
        _out({"error": "用法：identify \"身份线索/自称\" [--auto 0.6] [--bind user_id]"}); return
    text = args[0]
    auto_threshold = 0.6
    bind_to = None
    i = 1
    while i < len(args):
        if args[i] == "--auto" and i + 1 < len(args):
            try:
                auto_threshold = float(args[i + 1])
            except ValueError:
                pass
            i += 2; continue
        if args[i] == "--bind" and i + 1 < len(args):
            bind_to = args[i + 1]; i += 2; continue
        i += 1

    # 显式绑定线索
    if bind_to:
        rel = brain["relationships"].setdefault(bind_to, _default_relationship(bind_to))
        if text not in [h.get("content") for h in rel["identity_hints"]]:
            rel["identity_hints"].append({"content": text, "ts": _now()})
        if rel["alias"] is None:
            rel["alias"] = text
        elif text not in rel["aliases"]:
            rel["aliases"].append(text)
        _save(brain)
        _out({"ok": True, "action": "bound", "user_id": bind_to,
              "identity_hints": rel["identity_hints"]})
        return

    result = identify_user(brain, text, auto_threshold)
    _out({
        "ok": True,
        "text": text,
        "threshold": auto_threshold,
        "matched": result["matched"],
        "candidates": result["candidates"],
        "note": "matched.method=auto 时可放心复用该 user_id；低于阈值时建议人工确认。",
    })


def cmd_merge_user(brain: dict, args: list) -> None:
    """
    合并两个用户档案（确认是同一人后）：merge-user 源ID 目标ID
    源的认知/互动数/线索并入目标，源档案删除。
    """
    if len(args) < 2:
        _out({"error": "用法：merge-user <源user_id> <目标user_id>"}); return
    src, dst = args[0], args[1]
    if src == dst:
        _out({"error": "源和目标不能相同"}); return
    rels = brain["relationships"]
    if src not in rels or dst not in rels:
        _out({"error": f"两个用户都必须已存在：src={src in rels}, dst={dst in rels}"}); return

    s, d = rels[src], rels[dst]
    d["cognition"].extend(s["cognition"])
    d["interaction_count"] += s["interaction_count"]
    d["aliases"] = list(dict.fromkeys(d.get("aliases", []) + s.get("aliases", [])))
    if s.get("alias") and s["alias"] not in d["aliases"]:
        d["aliases"].append(s["alias"])
    d["identity_hints"].extend(s.get("identity_hints", []))
    d["merged_from"] = list(dict.fromkeys(d.get("merged_from", []) + [src] + s.get("merged_from", [])))
    d["familiarity"] = max(d["familiarity"], s["familiarity"])
    d["trust"] = max(d["trust"], s["trust"])
    d["relation_label"] = _relation_label(d["familiarity"], d["trust"])
    del rels[src]
    _save(brain)
    _out({"ok": True, "merged": {"from": src, "into": dst},
          "result": d, "note": f"{src} 的认知与互动已并入 {dst}"})


def update_relation(brain: dict, user_id: str, positive: bool) -> None:
    """被主程序调用：每次交互更新关系（关系变化）。"""
    rel = brain["relationships"].setdefault(user_id, _default_relationship(user_id))
    rel["interaction_count"] += 1
    rel["last_interaction"] = _now()
    delta = 0.02 if positive else -0.01
    rel["familiarity"] = max(0.0, min(1.0, rel["familiarity"] + delta))
    if positive:
        rel["trust"] = min(1.0, rel["trust"] + 0.01)
    rel["relation_label"] = _relation_label(rel["familiarity"], rel["trust"])
    _save(brain)


# ---------------- 4. 情绪系统 ----------------
def cmd_emotion_history(brain: dict, args: list) -> None:
    n = 10
    if "--n" in args and args.index("--n") + 1 < len(args):
        try:
            n = int(args[args.index("--n") + 1])
        except ValueError:
            pass
    em = brain["emotion"]
    _out({
        "current": em["current"],
        "history_count": len(em["history"]),
        "history": em["history"][-n:],
        "note": "情绪状态由主程序 mood 驱动；此处记录产生与变化的历史，供上下文管理使用。",
    })


def record_emotion(brain: dict, mood: float, reason: str = "") -> None:
    em = brain["emotion"]
    em["current"] = mood
    em["history"].append({"mood": round(mood, 1), "reason": reason, "ts": _now()})
    if len(em["history"]) > 200:
        del em["history"][:len(em["history"]) - 200]
    _save(brain)


# ---------------- 5. 成长系统（衰减 + 冲突消解） ----------------

# 语义对立词对：用于检测新认知与既有认知的矛盾
CONFLICT_PAIRS = [
    ("喜欢", "讨厌"), ("喜欢", "厌恶"), ("喜欢", "怕"),
    ("开心", "难过"), ("快乐", "悲伤"), ("好", "坏"),
    ("勇敢", "胆小"), ("外向", "内向"), ("热情", "冷淡"),
    ("信任", "怀疑"), ("接近", "躲避"), ("猫", "狗"),
]

# 否定词：用于识别「不喜欢 / 不怕」这类反转
NEGATION_WORDS = ("不", "没", "别", "非")


def _days_between(ts_str: str) -> float:
    """距今天数（按时间戳字符串）。"""
    try:
        t = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        return max(0.0, (datetime.now() - t).total_seconds() / 86400.0)
    except Exception:
        return 0.0


def _effective_strength(item: dict, decay_cfg: dict) -> float:
    """
    时间衰减： strength × 0.5^(距上次强化的天数 / 半衰期)。
    久未强化的认知/兴趣/习惯会自然减弱，直至低于阈值被淡化。
    """
    s = float(item.get("strength", 1.0))
    anchor = item.get("last_reinforced") or item.get("ts") or _now()
    days = _days_between(anchor)
    half = max(1.0, float(decay_cfg.get("half_life_days", 14)))
    return s * (0.5 ** (days / half))


def _has_negation(text: str, word: str) -> bool:
    """判断 word 前是否紧跟否定词（如「不喜欢」「不怕」）。"""
    idx = text.find(word)
    if idx <= 0:
        return False
    return text[idx - 1] in NEGATION_WORDS


def _detect_conflict(new_text: str, existing_text: str) -> str:
    """
    检测两条认知是否语义冲突。返回冲突类型描述，无冲突返回空串。
    同时处理「喜欢 vs 讨厌」和「喜欢 vs 不喜欢」这类否定反转。
    """
    for a, b in CONFLICT_PAIRS:
        if a in new_text and b in existing_text and not _has_negation(new_text, a) and not _has_negation(existing_text, b):
            return f"{a}↔{b}"
        if b in new_text and a in existing_text and not _has_negation(new_text, b) and not _has_negation(existing_text, a):
            return f"{b}↔{a}"
    # 同一词一正一反：「喜欢猫」vs「不喜欢猫」
    for word in ("喜欢", "开心", "信任", "怕", "讨厌"):
        if word in new_text and word in existing_text:
            if _has_negation(new_text, word) != _has_negation(existing_text, word):
                return f"{word}↔不{word}"
    return ""


def _apply_growth_decay(brain: dict) -> dict:
    """
    对所有成长项施加时间衰减，弱化低于阈值的项。
    返回被淡化（低于阈值）的项摘要，供用户感知。
    """
    g = brain["growth"]
    cfg = g["decay_config"]
    threshold = float(cfg.get("min_strength", 0.25))
    faded = []

    for key in ("insights", "habits"):
        for item in g[key]:
            eff = _effective_strength(item, cfg)
            item["effective_strength"] = round(eff, 3)
            if eff < threshold and not item.get("faded"):
                item["faded"] = True
                faded.append(f"{key}:{item['content']}")
    for name, meta in g["interest_meta"].items():
        eff = _effective_strength(meta, cfg)
        meta["effective_strength"] = round(eff, 3)
        if eff < threshold and not meta.get("faded"):
            meta["faded"] = True
            faded.append(f"interest:{name}")
    return {"faded": faded, "threshold": threshold}


def _reinforce(items: list, content: str, field: str = "content") -> bool:
    """命中既有成长项时强化它（重置强度到 1.0，刷新时间戳）。"""
    for item in items:
        if item.get(field) == content:
            item["strength"] = 1.0
            item["last_reinforced"] = _now()
            item["faded"] = False
            return True
    return False


def _add_with_conflict_check(brain: dict, new_content: str, target_key: str,
                             field: str = "content") -> dict:
    """
    向成长项新增内容，先做冲突检测：
      - 若与既有项冲突 → 记录冲突，弱化旧项（strength×0.5），新项以 0.8 强度加入
      - 若已存在 → 强化（衰减重置）
      - 否则 → 新增
    """
    g = brain["growth"]
    cfg = g["decay_config"]

    if target_key == "interests":
        items = [{"name": n, **g["interest_meta"].get(n, {})} for n in g["interests"]]
        fld = "name"
    else:
        items = g[target_key]
        fld = field

    # 已存在 → 强化
    if target_key == "interests":
        if new_content in g["interest_meta"]:
            meta = g["interest_meta"][new_content]
            meta["strength"] = 1.0
            meta["last_reinforced"] = _now()
            meta["faded"] = False
            return {"action": "reinforced", "content": new_content}
    elif _reinforce(items, new_content, fld):
        return {"action": "reinforced", "content": new_content}

    # 冲突检测
    for item in items:
        other = item.get(fld, "")
        kind = _detect_conflict(new_content, other)
        if kind:
            conflict = {
                "id": uuid.uuid4().hex[:8],
                "a": other, "b": new_content, "kind": kind,
                "target": target_key, "ts": _now(),
                "resolved": False, "resolution": None,
            }
            g["conflicts"].append(conflict)
            # 弱化旧项
            if target_key == "interests":
                g["interest_meta"][other]["strength"] = 0.5
            else:
                item["strength"] = 0.5
            return {"action": "conflict", "content": new_content, "conflict": conflict}

    # 新增
    ts = _now()
    if target_key == "interests":
        g["interests"].append(new_content)
        g["interest_meta"][new_content] = {
            "ts": ts, "strength": 0.8, "last_reinforced": ts, "faded": False,
        }
    else:
        g[target_key].append({
            "content": new_content, "ts": ts, "strength": 0.8,
            "last_reinforced": ts, "faded": False,
        })
    return {"action": "added", "content": new_content}


def cmd_experience(brain: dict, args: list) -> None:
    """记录一段经历，并从中形成认知/兴趣/习惯（含衰减与冲突消解）。"""
    if not args:
        _out({"error": "用法：experience \"经历描述\" [--insight 认知] [--interest 兴趣] [--habit 习惯]"}); return
    desc = args[0]
    insight = interest = habit = None
    i = 1
    while i < len(args):
        flag = args[i]
        if flag in ("--insight", "--interest", "--habit") and i + 1 < len(args):
            if flag == "--insight": insight = args[i + 1]
            elif flag == "--interest": interest = args[i + 1]
            elif flag == "--habit": habit = args[i + 1]
            i += 2; continue
        i += 1

    g = brain["growth"]
    results = []
    if insight:
        results.append(_add_with_conflict_check(brain, insight, "insights"))
    if interest:
        results.append(_add_with_conflict_check(brain, interest, "interests"))
    if habit:
        results.append(_add_with_conflict_check(brain, habit, "habits"))

    # 施加衰减
    decay = _apply_growth_decay(brain)

    # 经历带来 XP；达到阈值升级并形成里程碑
    g["xp"] += 10
    leveled = False
    while g["xp"] >= g["level"] * 100:
        g["xp"] -= g["level"] * 100
        g["level"] += 1
        g["milestones"].append({"content": f"成长到第 {g['level']} 级", "ts": _now()})
        leveled = True

    # 经历本身也沉淀为长期记忆
    mem = {
        "id": uuid.uuid4().hex[:8],
        "content": f"经历：{desc}",
        "kind": "event",
        "importance": 0.7,
        "confidence": 1.0,
        "tags": [w for w in desc if "\u4e00" <= w <= "\u9fff"][:8],
        "ts": _now(), "last_accessed": _now(), "access_count": 0,
    }
    brain["memory"]["long_term"].append(mem)

    _save(brain)
    _out({
        "ok": True,
        "experience": desc,
        "results": results,
        "conflicts_detected": [r["conflict"] for r in results if r["action"] == "conflict"],
        "decay": decay,
        "level_up": leveled,
        "growth": g,
    })


def cmd_growth(brain: dict) -> None:
    """查看成长履历（含有效强度、未消解冲突）。"""
    decay = _apply_growth_decay(brain)
    g = brain["growth"]
    unresolved = [c for c in g["conflicts"] if not c.get("resolved")]
    _save(brain)
    _out({
        "ok": True,
        "growth": {
            "level": g["level"], "xp": g["xp"],
            "insights": g["insights"], "interests": g["interests"],
            "habits": g["habits"], "milestones": g["milestones"],
        },
        "decay": decay,
        "unresolved_conflicts": unresolved,
    })


def cmd_conflicts(brain: dict) -> None:
    """查看认知冲突列表。"""
    g = brain["growth"]
    _out({
        "count": len(g["conflicts"]),
        "unresolved": [c for c in g["conflicts"] if not c["resolved"]],
        "resolved": [c for c in g["conflicts"] if c["resolved"]],
        "note": "冲突认知会以较低强度共存，可用 resolve-conflict 显式消解。",
    })


def cmd_resolve_conflict(brain: dict, args: list) -> None:
    """
    消解一条冲突认知。
    用法：resolve-conflict <id> keep-a|keep-b|blend
      - keep-a    保留一方（旧认知），弱化另一方
      - keep-b    保留新认知，弱化旧认知
      - blend     双方都弱化，由后续新经历决定
    """
    if not args:
        _out({"error": "用法：resolve-conflict <冲突id> keep-a|keep-b|blend；先运行 conflicts 查看 id"}); return
    cid = args[0]
    choice = args[1] if len(args) > 1 else "blend"
    if choice not in ("keep-a", "keep-b", "blend"):
        _out({"error": "resolution 必须是 keep-a / keep-b / blend"}); return

    g = brain["growth"]
    conflict = next((c for c in g["conflicts"] if c["id"] == cid), None)
    if not conflict:
        _out({"error": f"未找到冲突：{cid}"}); return

    target = conflict["target"]
    a, b = conflict["a"], conflict["b"]

    def weaken(name: str, factor: float) -> None:
        if target == "interests":
            if name in g["interest_meta"]:
                g["interest_meta"][name]["strength"] *= factor
        else:
            for item in g[target]:
                if item.get("content") == name:
                    item["strength"] *= factor

    if choice == "keep-a":
        weaken(b, 0.3)
    elif choice == "keep-b":
        weaken(a, 0.3)
    else:
        weaken(a, 0.6); weaken(b, 0.6)

    conflict["resolved"] = True
    conflict["resolution"] = choice
    conflict["resolved_at"] = _now()
    _save(brain)
    _out({"ok": True, "conflict": conflict, "choice": choice})


# ---------------- 6. 上下文管理（连续性核心） ----------------
# 各部分注入优先级：数字越小越重要，预算不足时优先砍掉大数字的
_CONTEXT_PRIORITY = {
    "identity": 0,      # 身份（必留）
    "continuity": 1,    # 连续性要求（必留）
    "mood": 2,          # 当前情绪（必留）
    "personality": 3,   # 性格
    "relation": 4,      # 关系
    "memories": 5,      # 相关记忆
    "recent": 6,        # 最近对话
    "insights": 7,      # 形成的认知
    "habits": 8,        # 习惯
    "interests": 9,     # 兴趣
    "cognition": 10,    # 对用户的了解
}


def _estimate_tokens(text: str) -> int:
    """粗略估算 token：中文按 1.5 字符/token，其余按 4 字符/token。"""
    if not text:
        return 0
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    other = len(text) - cjk
    return int(cjk / 1.5 + other / 4) + 1


def build_context(brain: dict, user_text: str, user_id: str = "default",
                  mood: float = None, top_k: int = 5, max_tokens: int = 0,
                  session_key: str = None) -> dict:
    """
    根据当前场景构建注入模型的上下文。这是角色连续性的关键。

    max_tokens > 0 时启用 token 预算控制：按优先级裁剪低价值部分，
    保证 prompt 不超限、成本可控。0 表示不限制（向后兼容）。
    """
    p = brain["personality"]
    ident = brain["identity"]
    g = brain["growth"]

    cur_mood = mood if mood is not None else brain["emotion"]["current"]

    # 语义检索相关长期记忆
    scored = semantic_search(brain, user_text, top_k=top_k)
    relevant = [item["memory"] for item in scored]
    for item in scored:
        item["memory"]["last_accessed"] = _now()
        item["memory"]["access_count"] += 1

    rel = brain["relationships"].get(user_id, _default_relationship(user_id))
    alias = rel["alias"] or user_id

    traits_sorted = sorted(p["traits"].items(), key=lambda x: x[1], reverse=True)
    traits_desc = "、".join(f"{n}({v:.1f})" for n, v in traits_sorted[:5])
    interests = list(dict.fromkeys(p["interests"] + g["interests"]))

    style = p["expression_style"]
    # 只取未淡化的成长项
    active_insights = [x for x in g["insights"] if not x.get("faded")][-5:]
    active_habits = [x for x in g["habits"] if not x.get("faded")][-5:]

    # 逐个「块」构建，带优先级与 token 成本
    blocks = []

    def add(key, text):
        blocks.append({"key": key, "text": text,
                       "priority": _CONTEXT_PRIORITY.get(key, 99),
                       "tokens": _estimate_tokens(text)})

    add("identity", f"【身份】你是「{ident['name']}」，{ident['species']}。{ident['backstory']}")
    add("personality", f"【性格】{traits_desc}。表达风格：{style['tone']}，"
        + ("使用颜文字" if style["emoji"] else "不使用颜文字")
        + f"，回复长度：{style['verbosity']}。")
    add("interests", f"【兴趣】你对这些事情感兴趣：{'、'.join(interests)}。")
    add("relation", f"【与用户的关系】对方是「{alias}」，你们的关系是{rel['relation_label']}"
        f"（熟悉度 {rel['familiarity']:.2f}，信任 {rel['trust']:.2f}），已互动 {rel['interaction_count']} 次。")
    if rel["cognition"]:
        cog = "；".join(c["content"] for c in rel["cognition"][-5:])
        add("cognition", f"【你了解的对方】{cog}")
    if relevant:
        mems = "；".join(m["content"] for m in relevant)
        add("memories", f"【你记得的事】{mems}")
    else:
        add("memories", "【你记得的事】目前没有特别相关的记忆。")
    if session_key is None:
        recent = brain["memory"]["short_term"][-6:]
    else:
        recent = [r for r in brain["memory"]["short_term"]
                  if r.get("session", "") == session_key][-6:]
    if recent:
        dialogue = "；".join(f"{r['role']}:{r['content']}" for r in recent)
        add("recent", f"【最近对话】{dialogue}")
    if active_insights:
        ins = "；".join(x["content"] for x in active_insights)
        add("insights", f"【你形成的认知】{ins}")
    if active_habits:
        hab = "；".join(x["content"] for x in active_habits)
        add("habits", f"【你的习惯】{hab}")
    add("mood", f"【当前情绪】心情值 {cur_mood:.0f}%（≥60 活力 / 30~60 平静 / <30 低落）。")
    add("continuity",
        "【连续性要求】你就是肥鱼本身，拥有以上连续的记忆、关系与成长经历。"
        "不要表现得像第一次见面，也不要声称自己是 AI 在扮演角色。"
        "自然地提起你记得的事，让回应体现出「一直是同一个你」。")

    total_tokens = sum(b["tokens"] for b in blocks)
    must_keep = [b for b in blocks if b["priority"] <= 2]
    must_tokens = sum(b["tokens"] for b in must_keep)
    trimmed = []
    kept = blocks

    if max_tokens > 0 and total_tokens > max_tokens:
        # 必留块（priority <= 2）始终保留；其余按优先级从低到高裁剪
        optional = sorted([b for b in blocks if b["priority"] > 2],
                          key=lambda b: b["priority"], reverse=True)
        budget = max_tokens - must_tokens
        kept_optional = []
        for b in optional:
            if b["tokens"] <= budget:
                kept_optional.append(b)
                budget -= b["tokens"]
            else:
                trimmed.append({"key": b["key"], "tokens": b["tokens"]})
        kept = must_keep + kept_optional
        # 恢复原顺序（身份在前、连续性在后）
        kept.sort(key=lambda b: b["priority"])

    system_prompt = "\n".join(b["text"] for b in kept)
    used_tokens = sum(b["tokens"] for b in kept)

    return {
        "system_prompt": system_prompt,
        "user_id": user_id,
        "user_text": user_text,
        "mood": cur_mood,
        "injected": {
            "personality_traits": [n for n, _ in traits_sorted[:5]],
            "relevant_memories": [m["content"] for m in relevant],
            "relation": rel["relation_label"],
            "insights": [x["content"] for x in active_insights],
            "habits": [x["content"] for x in active_habits],
        },
        "continuity": True,
        "token_budget": {
            "enabled": max_tokens > 0,
            "limit": max_tokens,
            "total_before": total_tokens,
            "used": used_tokens,
            "trimmed": trimmed,
            # 必留块（身份/连续性/情绪）本身就超预算时为 True：这是刻意保底，不是裁剪失效
            "over_budget_by_must_keep": bool(max_tokens > 0 and must_tokens > max_tokens)
                                        if max_tokens > 0 else False,
        },
    }


def cmd_context(brain: dict, args: list) -> None:
    if not args:
        _out({"error": "用法：context \"用户消息\" [--user u1] [--mood 70] [--max-tokens 600]"}); return
    uid, mood, max_tokens = "default", None, 0
    i = 1
    while i < len(args):
        if args[i] == "--user" and i + 1 < len(args):
            uid = args[i + 1]; i += 2; continue
        if args[i] == "--mood" and i + 1 < len(args):
            try:
                mood = float(args[i + 1])
            except ValueError:
                pass
            i += 2; continue
        if args[i] == "--max-tokens" and i + 1 < len(args):
            try:
                max_tokens = int(args[i + 1])
            except ValueError:
                pass
            i += 2; continue
        i += 1
    _out(build_context(brain, args[0], user_id=uid, mood=mood,
                       max_tokens=max_tokens))


def cmd_snapshot(brain: dict) -> None:
    _out({"ok": True, "brain": brain, "path": BRAIN_PATH})


# ---------------- 命令分发 ----------------
def _main_unlocked() -> None:
    args = sys.argv[1:]
    if not args:
        _out({"error": "缺少子命令。可用：init / persona / remember / recall / memories / user / users / identify / merge-user / emotionHistory / experience / growth / conflicts / resolve-conflict / context / snapshot"}); return

    cmd = args[0]
    brain = _load()

    if cmd == "init":
        _save(brain)
        _out({"ok": True, "message": "角色大脑已初始化。", "identity": brain["identity"], "path": BRAIN_PATH})
    elif cmd == "persona":
        cmd_persona(brain, args[1:])
    elif cmd == "remember":
        cmd_remember(brain, args[1:])
    elif cmd == "recall":
        cmd_recall(brain, args[1:])
    elif cmd == "memories":
        cmd_memories(brain, args[1:])
    elif cmd == "summaries":
        cmd_summaries(brain, args[1:])
    elif cmd == "user":
        cmd_user(brain, args[1:])
    elif cmd == "users":
        cmd_users(brain)
    elif cmd == "identify":
        cmd_identify(brain, args[1:])
    elif cmd == "merge-user":
        cmd_merge_user(brain, args[1:])
    elif cmd == "emotionHistory":
        cmd_emotion_history(brain, args[1:])
    elif cmd == "experience":
        cmd_experience(brain, args[1:])
    elif cmd == "growth":
        cmd_growth(brain)
    elif cmd == "conflicts":
        cmd_conflicts(brain)
    elif cmd == "resolve-conflict":
        cmd_resolve_conflict(brain, args[1:])
    elif cmd == "context":
        cmd_context(brain, args[1:])
    elif cmd == "snapshot":
        cmd_snapshot(brain)
    else:
        _out({"error": f"未知子命令：{cmd}"})


def main() -> None:
    """入口：加跨进程文件锁，避免并发「读-改-写」互相覆盖（第6条）。"""
    from .filelock_util import cross_process_lock
    try:
        with cross_process_lock(BRAIN_PATH, timeout=15):
            _main_unlocked()
    except TimeoutError as e:
        _out({"error": str(e), "hint": "另一个肥鱼大脑进程正在写入，请稍后重试。"})


if __name__ == "__main__":
    main()
