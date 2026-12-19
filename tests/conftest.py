import json
import os
import re
import sys
import tempfile
from pathlib import Path

# Keep every test run away from the real user folders.
os.environ.setdefault("ANISUB_HOME", tempfile.mkdtemp(prefix="anisub-tests-"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402

from anisub.core.llm import LLMConfig, Provider  # noqa: E402


class FakeProvider(Provider):
    """Stands in for an LLM: "translates" by wrapping each line in Arabic text."""

    def __init__(self, fail_first: int = 0, drop_line_when_over: int = 0):
        super().__init__(LLMConfig("fake", "fake-1"))
        self.calls = 0
        self.fail_first = fail_first
        self.drop_line_when_over = drop_line_when_over
        self.requests: list[dict] = []

    def complete(self, system: str, user: str, *, json_mode: bool = True) -> str:
        self.calls += 1
        payload = json.loads(user[: user.index("\n\nTranslate")])
        self.requests.append(payload)
        if self.calls <= self.fail_first:
            return "Sorry, here you go: not json"
        lines = payload["lines"]
        out = []
        for item in lines:
            tokens = "".join(re.findall(r"\[\[TAG_\d+\]\]", item["text"]))
            out.append({"id": item["id"], "translated": f"مرحبا {item['id']}{tokens} يا صديقي!"})
        if self.drop_line_when_over and len(lines) > self.drop_line_when_over:
            out.pop()
        return "```json\n" + json.dumps(out, ensure_ascii=False) + "\n```"


@pytest.fixture
def fake_provider():
    return FakeProvider()
