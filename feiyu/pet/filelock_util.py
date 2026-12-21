#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
并发安全工具（纯标准库）：原子写 + 跨进程文件锁。

解决多进程同时读写 JSON 时的两个问题：
  1. 写到一半崩溃 → 文件损坏（半截 JSON）
  2. 两个进程同时「读-改-写」→ 后写覆盖先写（丢更新）

方案：
  - atomic_write_json：先写同目录临时文件，fsync 后 os.replace 原子替换
  - cross_process_lock：上下文管理器，用 .lock 文件 + fcntl(Unix)/msvcrt(Win) 加锁

用法：
    from .filelock_util import atomic_write_json, cross_process_lock

    atomic_write_json(path, data)                       # 单次原子写
    with cross_process_lock(path):                      # 包住整个事务
        data = ...; atomic_write_json(path, data)
"""

import json
import os
import tempfile
import time
from contextlib import contextmanager

# Windows 用 msvcrt，Unix 用 fcntl
try:
    import msvcrt
    _IS_WIN = True
except ImportError:
    import fcntl
    _IS_WIN = False


@contextmanager
def cross_process_lock(path: str, timeout: float = 10.0):
    """
    跨进程互斥锁。锁文件为 <path>.lock。
    用法：with cross_process_lock(path): ...
    """
    lock_path = path + ".lock"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fh = open(lock_path, "a+")
    acquired = False
    try:
        if _IS_WIN:
            fh.seek(0)
            # msvcrt.locking 需要文件至少有 1 字节
            if fh.tell() == 0 or os.path.getsize(lock_path) == 0:
                fh.write("0")
                fh.flush()
            fh.seek(0)
            deadline = time.time() + timeout
            while not acquired:
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                except OSError:
                    if time.time() > deadline:
                        raise TimeoutError(f"获取文件锁超时：{lock_path}")
                    time.sleep(0.05)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            acquired = True
        yield
    finally:
        if acquired:
            try:
                if _IS_WIN:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        fh.close()


def atomic_write_json(path: str, data, indent: int = 2) -> None:
    """
    原子写 JSON：写临时文件 → fsync → os.replace 原子替换。
    保证任何时刻读取到的都是完整文件（旧的或新的），不会读到半截。
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=directory, suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)  # 原子替换（同文件系统）
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        raise
