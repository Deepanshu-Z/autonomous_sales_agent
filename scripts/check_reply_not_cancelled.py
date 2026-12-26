"""Self-check: a message that arrives while the bot is replying must not cancel that reply (a QR was once created but
never sent this way). It waits and is answered next; quick messages in a row are still answered together.
Offline, in-memory Redis. Run: python scripts/check_reply_not_cancelled.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
for key in ("SUPABASE_URL", "SUPABASE_KEY", "REDIS_URL", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"):
    os.environ[key] = ""
os.environ.update(OPENAI_API_KEY="offline-check", IDLE_DEBOUNCE_SECONDS="0.2", MAX_BURST_CAP_SECONDS="1")

from src.workers import batching, tasks


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key): return self.data.get(key)
    async def set(self, key, value): self.data[key] = value
    async def setex(self, key, ttl, value): self.data[key] = value
    async def rpush(self, key, value): self.data.setdefault(key, []).append(value)
    async def lrange(self, key, start, end): return list(self.data.get(key, []))
    async def delete(self, *keys): [self.data.pop(key, None) for key in keys]
    def pipeline(self, transaction=True): return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis): self.redis, self.calls = redis, []
    async def __aenter__(self): return self
    async def __aexit__(self, *exc): pass
    def __getattr__(self, name): return lambda *args: self.calls.append((name, args))
    async def execute(self): return [await getattr(self.redis, name)(*args) for name, args in self.calls]


LOG = []


async def slow_reply(phone, text, referral=None):
    LOG.append(f"start {text}")
    await asyncio.sleep(0.8)
    LOG.append(f"sent {text}")


async def run(*messages):
    """messages: (seconds to wait first, text). Returns what the bot did."""
    redis = FakeRedis()
    batching.get_async_redis_connection = tasks.get_async_redis_connection = lambda: redis
    LOG.clear()
    for wait, text in messages:
        await asyncio.sleep(wait)
        await batching.add_message_to_batch_async("fb_1", text)
    while batching._debounce_tasks:
        await asyncio.sleep(0.05)
    assert not redis.data, f"left in Redis: {redis.data}"
    return list(LOG)


async def main():
    tasks._execute_pipeline_async = slow_reply
    assert await run((0, "days"), (0.5, "group?")) == ["start days", "sent days", "start group?", "sent group?"], LOG
    assert await run((0, "days"), (0.4, "a"), (0.3, "b")) == ["start days", "sent days", "start a\nb", "sent a\nb"], LOG
    assert await run((0, "hi"), (0.1, "yoga")) == ["start hi\nyoga", "sent hi\nyoga"], LOG
    print("All checks passed: replies are never cancelled, no message is lost.")


asyncio.run(main())
