"""按会话和发送者保存的语气状态。仅生成固定提示，不拼接聊天原文。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class PetState:
    mood: int = 50
    affinity: int = 0

    def react(self, text: str) -> tuple["PetState", str]:
        upset = any(word in text for word in ("难过", "伤心", "焦虑", "好累", "害怕"))
        friendly = any(word in text for word in ("谢谢", "真棒", "喜欢你", "辛苦了"))
        hostile = any(word in text for word in ("讨厌你", "滚开", "笨蛋"))
        delta = -1 if hostile else 1 if friendly else 0
        # 普通消息让心情逐步回到中性。倾诉不降低好感度。
        recovery = (self.mood < 50) - (self.mood > 50)
        mood = self.mood + (10 * delta if delta else recovery)
        state = PetState(max(0, min(100, mood)), max(0, min(10, self.affinity + delta)))
        if upset:
            tone = "先温和地回应对方的感受，再提供帮助。"
        elif state.mood >= 60:
            tone = "语气轻快活泼。"
        elif state.mood < 30:
            tone = "语气平静克制，保持友善。"
        else:
            tone = "语气自然温和。"
        if state.affinity >= 3 and not upset:
            tone += "可用熟悉的朋友之间的口吻。"
        return state, tone
