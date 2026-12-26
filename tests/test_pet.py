from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from feiyu.core.pet import PetState
from feiyu.infrastructure.sqlite.store import SQLiteStore


class PetTests(unittest.TestCase):
    def test_scope_persistence_and_reset(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"
            store = SQLiteStore(path)
            store.initialize()
            group = "1:group:2"
            state = PetState(80, 3)
            store.remember(group, "q", "a", 1, pet=("3", state))
            store = SQLiteStore(path)
            store.initialize()
            self.assertEqual(store.pet_state(group, "3"), state)
            self.assertEqual(store.pet_state(group, "4"), PetState())
            for other in ("1:private:3", "1:group:5", "2:group:2"):
                self.assertEqual(store.pet_state(other, "3"), PetState())
                store.remember(other, "q", "a", 1, pet=("3", state))
            store.remember(group, "q", "a", 1, pet=("4", state))
            store.reset(group)
            self.assertEqual(store.history(group, 1), [])
            for sender in ("3", "4"):
                self.assertEqual(store.pet_state(group, sender), PetState())
            self.assertEqual(store.pet_state("1:private:3", "3"), state)

    def test_limits_and_comfort(self):
        high = PetState(100, 10)
        self.assertEqual(high.react("谢谢")[0], high)
        self.assertEqual(PetState(0, 0).react("滚开")[0], PetState(0, 0))
        state, tone = high.react("我很难过")
        self.assertEqual(state.affinity, 10)
        self.assertIn("感受", tone)
        self.assertNotIn("轻快", tone)
