# -*- coding: utf-8 -*-
"""
心情分档与模型提示词（由 deepseek_client.py 拆分而来）。

`pet.py` 只需要 mood_tone_level()；`service.py` 在拼装 system prompt 时需要
MOOD_TONE_PROMPTS / COMFORT_PROMPT。拆成独立模块后，飞鱼 Super 的
ChatModel 不必依赖 deepseek_client 的同步 HTTP 调用。
"""

MOOD_TONE_LEVELS = ((60.0, "energetic"), (30.0, "neutral"), (0.0, "low"))


def mood_tone_level(mood: float) -> str:
    """心情值 → 语气档名（energetic / neutral / low）。"""
    for threshold, name in MOOD_TONE_LEVELS:
        if mood >= threshold:
            return name
    return "low"


# 心情语气档 → 追加的行为指令
MOOD_TONE_PROMPTS = {
    "energetic": (
        "【当前心情：活力满满】你此刻心情非常好，回复要正面积极、充满活力，"
        "多用感叹号和鼓励的话语，语气轻快上扬。"
    ),
    "neutral": (
        "【当前心情：平静】你此刻心情平静，回复语气平静、中性、客观，"
        "不刻意夸张，也不过分低落。"
    ),
    "low": (
        "【当前心情：低落】你此刻心情低落，回复要沉默寡言，字数明显减少"
        "（尽量 1 句话以内），语气略带低落和疲惫，少用颜文字。"
    ),
}

# 用户表达负面情绪时追加的行为指令（对应 pet._process_negative 的 comfort_first）
COMFORT_PROMPT = (
    "【重要：用户正在表达负面情绪】请先温柔地安慰用户，"
    "然后暗示性地表示负面情绪似乎会传染给你，"
    "最后你的语气开始变得有些低落、负面。"
)
