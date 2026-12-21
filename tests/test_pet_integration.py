import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
import httpx

from feiyu.config import WS_PATH, Runtime
from feiyu.main import create_app
from feiyu.pet import configure_data_dir
from feiyu.pet import pet as pet_state


ADMIN = "local-test-admin-token"
ONEBOT = "local-test-onebot-token"
BOT_ID = 10001
USER_ID = 10002
WRITE = {"X-Feiyu-Request": "1"}
ONEBOT_HEADERS = {
    "Authorization": f"Bearer {ONEBOT}",
    "X-Self-ID": str(BOT_ID),
    "X-Client-Role": "Universal",
}


def event(message_id, text, user=USER_ID):
    return {
        "post_type": "message", "message_type": "private",
        "message_id": message_id, "user_id": user, "self_id": BOT_ID,
        "message": [{"type": "text", "data": {"text": text}}],
        "sender": {"role": "member"},
    }


class PetIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "test.sqlite3"
        self.requests = []
        self.runtime = Runtime(ADMIN, ONEBOT, "provider-test-key", self.database, action_timeout=0.4)

    def fake_model(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        prompt = body["messages"][-1]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": f"收到：{prompt}"}}]})

    def client(self):
        app = create_app(self.runtime, httpx.MockTransport(self.fake_model))
        return TestClient(app)

    def configure(self, client):
        client.post("/api/login", json={"token": ADMIN}, headers=WRITE)
        settings = client.get("/api/overview").json()["settings"]
        settings.update(model_base_url="https://example.test/v1", model_name="pet-test")
        response = client.put("/api/settings", json=settings, headers=WRITE)
        self.assertEqual(response.status_code, 200)

    def send_and_ack(self, socket, payload, expected):
        socket.send_json(payload)
        action = socket.receive_json()
        self.assertEqual(action["params"]["message"],
                         [{"type": "text", "data": {"text": expected}}])
        socket.send_json({"echo": action["echo"], "status": "ok", "retcode": 0})

    def test_chat_injects_pet_context_and_persists_to_database_dir(self):
        with self.client() as client:
            self.configure(client)
            with client.websocket_connect(WS_PATH, headers=ONEBOT_HEADERS) as socket:
                self.send_and_ack(socket, event(1, "你好"), "收到：你好")
                self.send_and_ack(socket, event(2, "今天开心"), "收到：今天开心")

            system = self.requests[0]["messages"][0]["content"]
            self.assertIn("【身份】", system)
            self.assertIn("【连续性要求】", system)
            pet_files = self.database.parent / "pet_state.json"
            brain_files = self.database.parent / "brain_state.json"
            self.assertTrue(pet_files.exists())
            self.assertTrue(brain_files.exists())
            state = json.loads(pet_files.read_text(encoding="utf-8"))
            self.assertEqual(state["mood_day"], pet_state._today())
            self.assertEqual(state["training"]["api_calls"], 2)
            brain = json.loads(brain_files.read_text(encoding="utf-8"))
            self.assertIn("10002", brain["relationships"])
            self.assertGreater(brain["relationships"]["10002"]["interaction_count"], 0)

    def test_sessions_have_isolated_short_term_memory(self):
        with self.client() as client:
            self.configure(client)
            with client.websocket_connect(WS_PATH, headers=ONEBOT_HEADERS) as socket:
                self.send_and_ack(socket, event(1, "甲的消息"), "收到：甲的消息")
                self.send_and_ack(socket, event(2, "乙的消息", user=10003), "收到：乙的消息")
            second_system = self.requests[1]["messages"][0]["content"]
            self.assertNotIn("甲的消息", second_system)
            self.assertIn("【身份】", second_system)

    def test_training_corpus_local_reply_skips_model(self):
        with self.client() as client:
            self.configure(client)
            configure_data_dir(self.database.parent)
            state = pet_state._load()
            state.setdefault("training", {})["corpus"] = [
                {"trigger": "你好", "response": "本地肥鱼回复"},
            ]
            pet_state._save(state)
            with client.websocket_connect(WS_PATH, headers=ONEBOT_HEADERS) as socket:
                self.send_and_ack(socket, event(1, "你好"), "本地肥鱼回复")
            self.assertEqual(self.requests, [])
            state = pet_state._load()
            self.assertEqual(state["training"]["local_hits"], 1)


if __name__ == "__main__":
    unittest.main()
