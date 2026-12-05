import asyncio

from gitlab_graphrag.ingest.ratelimit import RateLimiter
from gitlab_graphrag.ingest.source import GitLabSource


class FakeTime:
    """A clock that only moves when something sleeps."""

    def __init__(self):
        self.now = 0.0
        self.slept: list[float] = []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def limiter(per_minute, t):
    return RateLimiter(per_minute, clock=t.clock, sleep=t.sleep)


def test_requests_are_spaced_evenly():
    t = FakeTime()
    lim = limiter(60, t)  # one per second

    async def go():
        for _ in range(3):
            await lim.acquire()

    asyncio.run(go())
    assert t.slept == [1.0, 1.0]  # the first request is free, then one per second


def test_zero_disables_pacing():
    t = FakeTime()
    lim = limiter(0, t)

    async def go():
        for _ in range(5):
            await lim.acquire()

    asyncio.run(go())
    assert t.slept == []


def test_penalty_pauses_the_next_caller():
    t = FakeTime()
    lim = limiter(0, t)
    lim.penalize(30)
    asyncio.run(lim.acquire())
    assert sum(t.slept) == 30


def test_penalty_set_while_waiting_is_honoured():
    t = FakeTime()
    lim = limiter(60, t)

    async def go():
        await lim.acquire()
        await lim.acquire()  # waits for its slot (1s)
        lim.penalize(10)
        await lim.acquire()

    asyncio.run(go())
    assert sum(t.slept) >= 11


class Flaky429:
    """Answers 429 a few times, then succeeds."""

    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    async def call_json(self, name, arguments=None):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("MCP tool error: GitLab API error: 429 Too Many Requests")
        return {"id": "1", "path_with_namespace": "g/p", "web_url": "https://x/g/p"}


def test_a_429_cools_down_the_shared_limiter_and_then_succeeds():
    t = FakeTime()
    client = Flaky429(failures=2)
    lim = limiter(0, t)
    source = GitLabSource(client, limiter=lim, retry_base_delay=0)

    project = asyncio.run(source.get_project("g/p"))

    assert project.path_with_namespace == "g/p"
    assert client.calls == 3
    # two 429s, so the shared cooldown made later attempts wait it out
    assert sum(t.slept) >= 30


def test_gives_up_after_the_attempt_budget():
    t = FakeTime()
    client = Flaky429(failures=99)
    source = GitLabSource(client, limiter=limiter(0, t), retry_base_delay=0)
    try:
        asyncio.run(source.get_project("g/p"))
    except RuntimeError as exc:
        assert "429" in str(exc)
    else:
        raise AssertionError("expected the 429 to surface after retries")
    assert client.calls == 6
