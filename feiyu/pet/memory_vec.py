#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
语义向量检索 + 记忆摘要压缩（纯标准库实现）。

为角色大脑提供比"字符重叠"更强的记忆召回能力：

一、语义向量检索
  - 同义词/概念扩展：把"猫/猫咪/喵"等映射到同一概念 token，
    使"猫咪 configurable"能被"猫"召回，缓解字面匹配漏检。
  - 字符 n-gram + 概念 token 构成稀疏向量，TF-IDF 加权，余弦相似度排序。
  - 无第三方依赖；预留 embedding 接口，将来可替换为真实神经网络向量。

二、记忆摘要压缩
  - 短期记忆超限时不再直接丢弃，而是把旧对话压缩为一条
    kind=summary 的长期记忆，保留关键信息，可被检索召回。
  - 提取式摘要（无成本，不调用任何外部 API）。

作者注：这是"轻量语义"，不是神经网络 embedding。真正的语义检索需要
向量模型（如 text-embedding-3 / bge），本模块的设计为可插拔替换留了接口。
"""

import math
import re

# ---------------- 概念扩展表 ----------------
# 每组第一个词作为 canonical 概念 token；组内任意词出现都会激活该概念。
SYNONYM_GROUPS = [
    ["猫", "猫咪", "小猫", "喵", "喵星人"],
    ["狗", "狗狗", "小狗", "汪", "狗子"],
    ["开心", "高兴", "快乐", "愉快", "欢喜", "兴奋"],
    ["难过", "伤心", "悲伤", "低落", "难受", "沮丧"],
    ["喜欢", "喜爱", "中意", "爱好", "爱"],
    ["讨厌", "厌恶", "烦", "不喜欢", "反感"],
    ["烟花", "焰火", "烟火", "礼花"],
    ["星星", "星辰", "星空", " Star"],
    ["生日", "诞辰", "生辰"],
    ["上海", "魔都", "沪"],
    ["北京", "帝都", "京城"],
    ["天气", "下雨", "雨天", "晴天", "阴天", "多云"],
    ["吃饭", "吃", "美食", "饭", "用餐"],
    ["熬夜", "晚睡", "通宵"],
    ["工作", "上班", "加班", "职场"],
    ["学习", "读书", "看书", "复习"],
    ["游戏", "打游戏", "玩游戏"],
    ["音乐", "听歌", "唱歌", "歌曲"],
    ["旅行", "旅游", "出游", "出门玩"],
    ["家", "家里", "回家", "家人"],
    ["主人", "你", "朋友", "伙伴"],
    ["害怕", "恐惧", "怕", "惊吓"],
    ["感谢", "谢谢", "感激", "感谢你"],
    ["道歉", "对不起", "抱歉", "对不起你"],
    ["秘密", "隐私", "悄悄话"],
    ["密码", "口令", "pin"],
]

# 停用字符：不构成语义
STOP_CHARS = set("的了着过是在我和你他她它们个这那之与及或为以于把被从对给让使很太也都还就又而但如果因为所以")

# 构建词 -> 概念 的映射
_WORD2CONCEPT = {}
for _group in SYNONYM_GROUPS:
    _canonical = _group[0]
    for _w in _group:
        _WORD2CONCEPT[_w] = _canonical


def _is_cjk(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def tokenize(text: str) -> list:
    """
    把文本切成 token 列表：
      - 中文：单字 + 相邻 bigram（跳过停用字）
      - 英文/数字：连续单词
      - 概念 token：命中同义词组时加入 canonical 概念（带 # 前缀）
    """
    text = text or ""
    tokens = []

    # 概念 token（同义扩展）
    for word, concept in _WORD2CONCEPT.items():
        if word in text:
            tokens.append("#" + concept)

    # 中文字符与 bigram
    cjk_seq = [c for c in text if _is_cjk(c) and c not in STOP_CHARS]
    tokens.extend(cjk_seq)
    for i in range(len(cjk_seq) - 1):
        tokens.append(cjk_seq[i] + cjk_seq[i + 1])

    # 英文/数字单词
    for w in re.findall(r"[a-zA-Z0-9]+", text.lower()):
        tokens.append(w)

    return tokens


def compute_idf(documents: list) -> dict:
    """计算 IDF = log((N+1)/(df+1)) + 1。"""
    n = len(documents)
    df = {}
    for doc in documents:
        for t in set(tokenize(doc)):
            df[t] = df.get(t, 0) + 1
    return {t: math.log((n + 1) / (cnt + 1)) + 1 for t, cnt in df.items()}


def text_vector(text: str, idf: dict) -> dict:
    """生成稀疏向量 {token: tf * idf}。"""
    toks = tokenize(text)
    tf = {}
    for t in toks:
        tf[t] = tf.get(t, 0) + 1
    vec = {}
    for t, cnt in tf.items():
        weight = (1 + math.log(cnt)) * idf.get(t, 1.0)
        # 概念 token 加权：语义命中的贡献更大
        if t.startswith("#"):
            weight *= 2.0
        vec[t] = weight
    return vec


def cosine(v1: dict, v2: dict) -> float:
    if not v1 or not v2:
        return 0.0
    # 遍历较短的向量
    if len(v1) > len(v2):
        v1, v2 = v2, v1
    dot = sum(w * v2.get(t, 0.0) for t, w in v1.items())
    n1 = math.sqrt(sum(w * w for w in v1.values()))
    n2 = math.sqrt(sum(w * w for w in v2.values()))
    return dot / (n1 * n2) if n1 and n2 else 0.0


def semantic_search(brain: dict, query: str, top_k: int = 5,
                    min_score: float = 0.02) -> list:
    """
    语义检索长期记忆。返回 [{score, similarity, memory}, ...]。

    score = 语义相似度 × 0.7 + 重要性 × 0.3
    """
    lt = brain.get("memory", {}).get("long_term", [])
    if not lt:
        return []

    idf = compute_idf([m.get("content", "") for m in lt])
    qvec = text_vector(query, idf)

    scored = []
    for m in lt:
        dvec = text_vector(m.get("content", ""), idf)
        sim = cosine(qvec, dvec)
        score = sim * 0.7 + float(m.get("importance", 0.5)) * 0.3
        if score >= min_score:
            scored.append({"score": round(score, 4),
                           "similarity": round(sim, 4),
                           "memory": m})
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


# ---------------- 摘要压缩 ----------------
def extractive_summary(messages: list, max_chars: int = 120) -> str:
    """
    提取式摘要：只抽取用户消息（信息量最高），去重后连接。

    设计取舍：assistant 的回复多为寒暄（"好的呢""我记住了"），
    沉淀成长期记忆是噪声，因此默认只保留用户说过的话。
    若无用户消息则返回空串（调用方据此跳过生成摘要）。
    """
    user_lines = []
    for m in messages:
        role = m.get("role", "")
        content = (m.get("content") or "").strip()
        if role == "user" and content and content not in user_lines:
            user_lines.append(content)
    if not user_lines:
        return ""  # 纯 assistant 消息不值得沉淀
    summary = "；".join(user_lines)
    if len(summary) > max_chars:
        summary = summary[:max_chars] + "…"
    return summary
