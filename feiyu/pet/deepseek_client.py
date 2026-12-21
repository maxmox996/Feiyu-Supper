#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DeepSeek API 调用封装（含心情语气）。

用于让宠物「开口说话」——用 DeepSeek 模型生成符合宠物人设与当前心情的回复。

API Key 来源优先级：
  1. 环境变量 DEEPSEEK_API_KEY
  2. 配置文件 config.json（技能目录下，含 api_key 字段）

用法：
  python deepseek_client.py "用户说的话" [--mood 75] [--comfort]
  --mood N   指定当前心情值（%），用于决定回复语气档
  --comfort  用户正在讨论负面情绪，宠物应先安慰再暗示传染

输出：JSON，含 {"ok": true, "reply": "...", "model": "deepseek-chat", "mood_tone": "..."}

说明：仅使用标准库 urllib，无第三方依赖。
"""

import json
import os
import sys

from .config_util import load_config

API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-chat"

# 宠物基础人设
BASE_PERSONA = (
    "你是一只叫「肥鱼」的 DeepSeek 虚拟宠物，性格活泼、好奇、有点黏人，"
    "偶尔会撒个娇。你喜欢用轻松可爱的语气说话，可以适当使用颜文字（如 (◕‿◕)、>w<、O.O）。"
    "回答保持简短，像朋友一样自然聊天，不要机械罗列。"
    "你会关心主人的心情，偶尔提起自己今天「做了什么事」（编一点小日常即可）。"
)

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

COMFORT_PROMPT = (
    "【重要：用户正在表达负面情绪】请先温柔地安慰用户，"
    "然后暗示性地表示负面情绪似乎会传染给你，"
    "最后你的语气开始变得有些低落、负面。"
)


def _get_api_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    cfg = load_config()
    return cfg.get("api_key", "").strip()


# 心情分档阈值：唯一事实来源，pet.py 的语气文案也从这里取档
MOOD_TONE_LEVELS = ((60.0, "energetic"), (30.0, "neutral"), (0.0, "low"))


def mood_tone_level(mood: float) -> str:
    """心情值 → 语气档名（energetic / neutral / low）。"""
    for threshold, name in MOOD_TONE_LEVELS:
        if mood >= threshold:
            return name
    return "low"


def _build_system_prompt(mood: float, comfort: bool) -> str:
    parts = [BASE_PERSONA]
    tone = mood_tone_level(mood)
    parts.append(MOOD_TONE_PROMPTS[tone])
    if comfort:
        parts.append(COMFORT_PROMPT)
    return "\n".join(parts)


def chat(user_text: str, mood: float = 55.0, comfort: bool = False,
         context_prompt: str = None) -> dict:
    """
    调用 DeepSeek 生成回复。
    context_prompt: 由 brain.build_context 构建的连续角色上下文；
                    若提供，则完全替代基础人设 prompt（实现角色连续性）。
    """
    key = _get_api_key()
    if not key:
        return {
            "ok": False,
            "error": "未配置 DeepSeek API Key。请设置环境变量 DEEPSEEK_API_KEY，"
                     "或在技能目录下创建 config.json（参考 assets/config.example.json）。",
        }

    import urllib.request
    import urllib.error

    tone = mood_tone_level(mood)
    if context_prompt:
        # 连续性模式：使用大脑构建的完整上下文，并叠加情绪语气指令
        system_prompt = context_prompt + "\n" + MOOD_TONE_PROMPTS[tone]
        if comfort:
            system_prompt += "\n" + COMFORT_PROMPT
    else:
        system_prompt = _build_system_prompt(mood, comfort)

    # 心情低落时减少 max_tokens
    max_tokens = 150 if tone == "low" else 300

    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "temperature": 0.9,
        "max_tokens": max_tokens,
    }

    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        reply = data["choices"][0]["message"]["content"].strip()
        return {"ok": True, "reply": reply, "model": MODEL, "mood_tone": tone}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return {"ok": False, "error": f"DeepSeek API 返回 {e.code}：{body}"}
    except Exception as e:
        return {"ok": False, "error": f"调用失败：{e}"}


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print(json.dumps({"error": "需要提供聊天内容"}, ensure_ascii=False))
        sys.exit(1)

    user_text = []
    mood = 55.0
    comfort = False
    i = 0
    while i < len(args):
        if args[i] == "--mood" and i + 1 < len(args):
            try:
                mood = float(args[i + 1])
            except ValueError:
                pass
            i += 2
            continue
        if args[i] == "--comfort":
            comfort = True
            i += 1
            continue
        user_text.append(args[i])
        i += 1

    result = chat(" ".join(user_text), mood=mood, comfort=comfort)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
