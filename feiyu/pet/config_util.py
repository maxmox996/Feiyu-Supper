#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
技能配置读取（单一口径）。

`weather.py` 与 `deepseek_client.py` 都需要读技能目录下的 `config.json`，
原先各写了一份 SKILL_DIR / CONFIG_PATH / _load_config，这里统一到一处，
避免两份实现随时间漂移（例如只有一边补了异常处理或换了路径）。

config.json 结构见 `assets/config.example.json`：
  - api_key     DeepSeek API Key（也可用环境变量 DEEPSEEK_API_KEY）
  - city        默认城市
  - latitude / longitude  默认坐标（优先于城市名）
"""

import json
import os

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_PATH = os.path.join(SKILL_DIR, "config.json")


def load_config() -> dict:
    """读取 config.json；文件不存在时返回空 dict。"""
    if not os.path.exists(CONFIG_PATH):
        return {}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)
