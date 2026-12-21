#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
宠物隐私密码模块。

用 PBKDF2-HMAC-SHA256 加盐哈希存储密码，绝不存明文。

用途：保护宠物的隐私数据（好感度、心情、聊天记录、日记）。
「真正的人是看不到别人内心好感度的」——查看这些数据需要密码。

密码存储：data/password.json
  {
    "salt": "<16字节随机盐的十六进制>",
    "hash": "<PBKDF2 结果的十六进制>",
    "iterations": 120000,
    "created_at": "..."
  }

用法（作为 pet.py 的子命令）：
  python pet.py set-password "新密码"          # 首次设置（已存在则报错，需用 change）
  python pet.py change-password "旧" "新"      # 修改密码
  python pet.py verify-password "密码"         # 验证密码（返回 ok:true/false）
  python pet.py has-password                   # 检查是否已设置密码

设计约定：
  - 查看类操作（status 的好感度/心情、get-chat、get-diary）需要密码
  - 互动类操作（chat、diary 写、feed、weather）不需要密码
"""

import hashlib
import json
import os
import secrets

from .filelock_util import atomic_write_json

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_PWD_PATH = os.path.join(SKILL_DIR, "data", "password.json")
PWD_PATH = os.environ.get("DEEPSEEK_PET_PASSWORD", DEFAULT_PWD_PATH)

ITERATIONS = 120000


def _load_pwd() -> dict:
    if not os.path.exists(PWD_PATH):
        return {}
    with open(PWD_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_pwd(data: dict) -> None:
    """原子写 + 跨进程锁，避免并发写入破坏密码文件。"""
    atomic_write_json(PWD_PATH, data)


def has_password() -> bool:
    """是否已设置密码。"""
    return os.path.exists(PWD_PATH) and bool(_load_pwd().get("hash"))


def set_password(password: str) -> dict:
    """首次设置密码。若已存在则返回错误。"""
    if has_password():
        return {"ok": False, "error": "已设置过密码，请使用 change-password 修改。"}
    if not password or len(password) < 4:
        return {"ok": False, "error": "密码至少 4 位。"}

    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    data = {
        "salt": salt.hex(),
        "hash": digest.hex(),
        "iterations": ITERATIONS,
        "created_at": _now(),
    }
    _save_pwd(data)
    return {"ok": True, "message": "密码已设置。查看好感度/心情/聊天记录/日记时需要输入密码。"}


def change_password(old: str, new: str) -> dict:
    """修改密码，需验证旧密码。"""
    if not verify_password(old):
        return {"ok": False, "error": "旧密码错误。"}
    if not new or len(new) < 4:
        return {"ok": False, "error": "新密码至少 4 位。"}
    return set_password_force(new)


def set_password_force(password: str) -> dict:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    data = {
        "salt": salt.hex(),
        "hash": digest.hex(),
        "iterations": ITERATIONS,
        "created_at": _now(),
    }
    _save_pwd(data)
    return {"ok": True, "message": "密码已更新。"}


def verify_password(password: str) -> bool:
    """验证密码是否正确。"""
    if not has_password():
        # 未设置密码时，任何密码都「视为未设置」，返回 False 表示需要先设置
        return False
    if not password:
        return False
    data = _load_pwd()
    salt = bytes.fromhex(data["salt"])
    expected = data["hash"]
    iterations = int(data.get("iterations", ITERATIONS))
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return secrets.compare_digest(digest.hex(), expected)


def _now() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
