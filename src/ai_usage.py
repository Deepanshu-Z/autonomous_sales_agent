"""
ai_usage.py — records the tokens OpenAI reports for every AI call (Supabase `ai_usage`, shown on the CRM dashboard).

It is a LangChain global callback, registered when `src` is imported, so every ChatOpenAI call in every
process is counted without touching the call sites. The table is created by
CRM_sales_agent/supabase/dashboard_stats.sql.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tracers.context import register_configure_hook

logger = logging.getLogger(__name__)
TABLE = "ai_usage"
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ai-usage")  # never delays a reply


def usage_rows(response) -> list:
    """Rows for a LangChain LLMResult: one per generation that reports its token usage."""
    rows = []
    for generations in response.generations:
        for generation in generations:
            message = getattr(generation, "message", None)
            usage = getattr(message, "usage_metadata", None)
            if usage:
                rows.append({
                    "model": (message.response_metadata or {}).get("model_name"),
                    "input_tokens": usage.get("input_tokens", 0),
                    "output_tokens": usage.get("output_tokens", 0),
                })
    return rows


def save_rows(rows: list) -> None:
    # ponytail: one insert per AI call; batch them if call volume ever makes this show up.
    try:
        from src.services.supabase_client import supabase
        if supabase is not None:
            supabase.table(TABLE).insert(rows).execute()
    except Exception as exc:  # usage statistics must never affect the bot
        logger.warning(f"[ai_usage] Not recorded: {exc}")


class _UsageRecorder(BaseCallbackHandler):
    def on_llm_end(self, response, **kwargs):
        rows = usage_rows(response)
        if rows:
            _writer.submit(save_rows, rows)


# The ContextVar's default keeps the recorder active in every thread and asyncio task.
_recorder = ContextVar("ai_usage_recorder", default=_UsageRecorder())
register_configure_hook(_recorder, inheritable=True)
