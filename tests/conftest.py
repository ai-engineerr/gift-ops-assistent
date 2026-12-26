import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from app.store import Store  # noqa: E402


class FakeLLM:
    """Replays scripted model messages and records what the loop sent."""
    state = "ready"

    def __init__(self, *script):
        self.script, self.sent = list(script), []

    def chat(self, messages, tools=None):
        self.sent.append((json.loads(json.dumps(messages)), tools))
        msg = self.script.pop(0) if len(self.script) > 1 else self.script[0]  # last one repeats
        return {"role": "assistant", "content": msg} if isinstance(msg, str) else msg

    def loaded(self):
        return True


def call(name, **args):
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "ops.db")
