"""Test env: throwaway SQLite, no real keys, AI calls raise AIUnavailable unless a test patches them."""

import os
import tempfile

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_db}", "VERCEL_ENV": "development", "GEMINI_API_KEYS": "",
    "GEMINI_KEYS_TEXT": "", "GEMINI_KEYS_EMBED": "", "GEMINI_KEYS_LIVE": "",
    "SEED_ACCOUNTS": "free:123:free,demo:123:pro,staff:123:pro:staff", "CRON_SECRET": "cron-secret",
    "LLM_PROVIDER": "replay", "EMBED_PROVIDER": "local", "LLM_RECORD": "false", "JOB_SOURCES": "simplify", "APP_ORIGIN": "http://testserver",
    "UPSTASH_REDIS_REST_URL": "", "RESEND_API_KEY": "", "BILLING_PROVIDER": "stub",  # tests exercise the demo billing lifecycle; prod default is "disabled"
    "STRIPE_SECRET_KEY": "",
})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.jobs import service as jobs_service  # noqa: E402
from app.jobs.providers import NormJob  # noqa: E402
from app.main import app  # noqa: E402

RESUME = """Jordan Lee
jordan@school.edu
EDUCATION
B.S. Information Science, State University, 2027
EXPERIENCE
Research Assistant, Survey Lab, 2025-2026
• Responsible for cleaning data for the lab.
• Built a Python pipeline that merged 3 survey waves (4,200 responses) and cut prep time from a day to an hour.
• Presented research findings at weekly meetings to the PI and 6 researchers.
PROJECTS
• Built SQL dashboards in Excel tracking club membership for 120 members.
SKILLS
Python, R, SQL, Excel, survey design, statistics
"""
JD = ("We're hiring an Associate Product Analyst. You'll use SQL and Python to clean and analyze data, build dashboards "
      "in Tableau, and present findings to stakeholders. Required: SQL, Excel, statistics, Tableau. Preferred: A/B "
      "testing, dbt. You will partner with product managers to design experiments and report on outcomes weekly.")


@pytest.fixture(autouse=True)
def offline_jobs(monkeypatch):
    """No network in tests: a fake provider returns a few postings (test doubles live only in tests/)."""
    monkeypatch.setattr(jobs_service, "PROVIDERS", {"test": lambda client, q: list(TEST_JOBS)})
    jobs_service._CACHE.clear()
    from app.jobs import simplify
    monkeypatch.setattr(simplify, "ensure_fresh", lambda db: None)


@pytest.fixture(autouse=True)
def hermetic_ai(tmp_path, monkeypatch):
    """Every test starts on an empty replay store (no recordings → AIUnavailable → features degrade)."""
    from app.ai import llm

    monkeypatch.setattr(llm, "RECORDINGS", tmp_path / "recordings")
    llm.reset()
    yield
    llm.reset()


class FakeProvider:
    """Scripted LLMProvider: `replies[route]` is a value or a callable(call) for generate_json/text, and for
    run_agent a list of (tool, args) steps that are executed against the real tools."""

    name = "fake"

    def __init__(self, replies: dict | None = None):
        self.replies, self.calls = dict(replies or {}), []

    def available(self):
        return True

    def _reply(self, call):
        from app.ai.llm import AIUnavailable

        self.calls.append(call)
        if call.route not in self.replies:
            raise AIUnavailable(f"fake: no reply for {call.route}")
        r = self.replies[call.route]
        return r(call) if callable(r) else r

    def generate_json(self, schema, call):
        return schema.model_validate(self._reply(call))

    def generate_text(self, call):
        return str(self._reply(call))

    def stream_text(self, call):
        yield self.generate_text(call)

    def run_agent(self, call, tools, final_tool, max_steps):
        from app.ai.base import AgentResult, run_tool

        by_name, trace = {t.name: t for t in tools}, []
        for step, (name, args) in enumerate(self._reply(call)[:max_steps]):
            if name == final_tool:
                return AgentResult(final=args, trace=[*trace, {"step": step, "tool": name}])
            trace.append({"step": step, "tool": name, "args": args, "result_preview": str(run_tool(by_name, name, args))[:200]})
        return AgentResult(final=None, trace=trace)


@pytest.fixture
def fake_llm(monkeypatch):
    """Install a FakeProvider; tests fill `fake_llm.replies[route]`."""
    from app.ai import llm

    fake = FakeProvider()
    monkeypatch.setattr(llm, "_provider", fake)
    return fake


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _login(username: str):
    c = TestClient(app)
    c.__enter__()
    assert c.post("/api/auth/login", json={"username": username, "password": "123"}).status_code == 200
    return c


@pytest.fixture
def staff():
    """Lazily logged-in staff client (only built by the tests that ask for it)."""
    c = _login("staff")
    yield c
    c.__exit__(None, None, None)


@pytest.fixture
def student():
    c = _login("demo")
    yield c
    c.__exit__(None, None, None)


def sse(resp):
    import json
    return [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]


TEST_JOBS = [
    NormJob("test", "1", "Associate Product Analyst", "Acme", "Boston, MA", "Full-time", "Hybrid", False, None, "",
            "Use SQL and Python to build dashboards in Tableau. Required: SQL, Excel, statistics. Preferred: dbt.", ["SQL"]),
    NormJob("test", "2", "Data Analyst Intern", "Globex", "Remote", "Internship", "Remote", True, None, "",
            "Clean data with Python and SQL; present findings to stakeholders.", ["Python"]),
    NormJob("test", "3", "Research Analyst", "Initech", "Ithaca, NY", "Full-time", "On-site", False, None, "",
            "R, statistics and survey design for lab studies. Analyst role.", ["R"]),
]
