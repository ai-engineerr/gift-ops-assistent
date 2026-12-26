import pytest
from conftest import FakeLLM, call
from fastapi.testclient import TestClient

from app import main
from app.llm import ModelUnavailable, Ollama


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "ops.db"))
    monkeypatch.setattr(Ollama, "prepare", lambda self: None)
    return lambda: TestClient(main.app)


def test_chat_returns_answer_and_tool_calls_and_order_survives_restart(client):
    with client() as c:
        main.app.state.llm = FakeLLM(call("create_work_order", building="Tower 2", issue="water_leak"),
                                     "Raised WO-0001 as P1 for PLB-1.")
        r = c.post("/chat", json={"session_id": "s", "message": "Raise a work order for the leak in Tower 2"}).json()
        assert r["answer"] == "Raised WO-0001 as P1 for PLB-1."
        assert r["tool_calls"][0]["arguments"] == {"building": "Tower 2", "issue": "water_leak"}
    with client() as c:  # new app lifespan, same database file
        orders = c.get("/work-orders").json()
        assert [(o["id"], o["team"]) for o in orders] == [("WO-0001", "PLB-1")]


def test_health_and_not_ready(client):
    with client() as c:
        main.app.state.llm.loaded = lambda: False
        assert c.get("/health").json()["model_loaded"] is False
        assert c.post("/chat", json={"session_id": "s", "message": "hi"}).status_code == 503
        main.app.state.llm = FakeLLM("Hello.")
        assert c.get("/health").json()["status"] == "ok"


@pytest.mark.parametrize("body", [{"message": "hi"}, {"session_id": "", "message": "hi"},
                                  {"session_id": "s", "message": "   "}, {"session_id": "s", "message": "x" * 2001}])
def test_bad_requests(client, body):
    with client() as c:
        main.app.state.llm = FakeLLM("Hello.")
        assert c.post("/chat", json=body).status_code == 422


def test_model_server_failure_is_a_503(client):
    class Down(FakeLLM):
        def chat(self, *a, **k):
            raise ModelUnavailable("model server error")
    with client() as c:
        main.app.state.llm = Down("")
        assert c.post("/chat", json={"session_id": "s", "message": "hi"}).status_code == 503
