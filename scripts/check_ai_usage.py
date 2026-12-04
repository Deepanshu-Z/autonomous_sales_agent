"""Check the dashboard statistics the bot records. No network, no writes.

Run:  python scripts/check_ai_usage.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx
from langchain_openai import ChatOpenAI

import src.ai_usage as ai_usage
from src.services.payment_ledger import qr_event_rows

SAVED = []
ai_usage.save_rows = SAVED.extend

# A real ChatOpenAI against a fake OpenAI server, so the library path is the production one.
BODY = {
    "id": "x", "object": "chat.completion", "created": 0, "model": "gpt-test",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "{}"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 120, "completion_tokens": 7, "total_tokens": 127},
}
transport = httpx.MockTransport(lambda request: httpx.Response(200, json=BODY))
llm = ChatOpenAI(model="gpt-test", api_key="sk-test", max_retries=0,
                 model_kwargs={"response_format": {"type": "json_object"}},
                 http_client=httpx.Client(transport=transport),
                 http_async_client=httpx.AsyncClient(transport=transport))


async def calls_from_async_code():
    await llm.ainvoke("hi")                           # how the bot replies
    await asyncio.to_thread(llm.invoke, "hi")         # a sync call on a worker thread


llm.invoke("hi")
asyncio.run(calls_from_async_code())
ai_usage._writer.shutdown(wait=True)
assert SAVED == [{"model": "gpt-test", "input_tokens": 120, "output_tokens": 7}] * 3, SAVED

qrs = [
    {"id": "qr_1", "created_at": 1796322600, "notes": {"phone": "919000000001"}},
    {"id": "qr_2", "created_at": 1796322600, "notes": {}},        # no lead number: skipped
    {"id": "qr_3", "created_at": 1796322600, "notes": []},        # Razorpay sends [] for empty notes
]
assert qr_event_rows(qrs) == [
    {"qr_id": "qr_1", "phone": "919000000001", "created_at": "2026-12-03T18:30:00+00:00"},
], qr_event_rows(qrs)

print("OK: every AI call records its tokens once; QR events keep only QRs with a lead number")
