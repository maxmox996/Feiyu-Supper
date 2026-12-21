# -*- coding: utf-8 -*-
"""
feiyu.pet —— 从 deepseek-pet 技能适配而来的虚拟宠物内核。

子模块：
  - pet.py           好感度 / 心情 / 聊天记录 / 日记 / 训练语料
  - brain.py         人格 / 记忆 / 关系 / 情绪 / 成长 / 上下文
  - memory_vec.py    轻量语义检索 + 摘要压缩
  - filelock_util.py 原子写 + 跨进程锁
  - weather.py       天气（Open-Meteo）
  - password.py      隐私密码（PBKDF2）
  - tone.py          心情分档与提示词
  - service.py       供 OneBot 调用的集成层

集成函数按需加载，避免 `python -m feiyu.pet.pet` 时提前导入子模块。
"""

__all__ = ["configure_data_dir", "prepare_turn", "finalize_turn"]


def __getattr__(name):
    if name in __all__:
        from . import service
        return getattr(service, name)
    raise AttributeError(name)
