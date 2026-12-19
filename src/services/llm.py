"""
llm.py — Single source of truth for LLM model selection and client creation.
Change DEFAULT_MODEL here (or set OPENAI_MODEL / OPENROUTER_*_MODEL in .env).
"""

import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

_local_env = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")
load_dotenv(_local_env)
load_dotenv()

DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_REASONING_EFFORT = "none"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def get_model_name(role: str = "reply") -> str:
    """Resolve model name from env overrides, falling back to DEFAULT_MODEL."""
    if os.getenv("OPENROUTER_API_KEY"):
        env_key = "OPENROUTER_EXTRACTOR_MODEL" if role == "extractor" else "OPENROUTER_REPLY_MODEL"
        return os.getenv(env_key) or os.getenv("OPENROUTER_MODEL") or f"openai/{DEFAULT_MODEL}"
    if role == "extractor":
        return os.getenv("OPENAI_EXTRACTOR_MODEL") or os.getenv("OPENAI_MODEL") or DEFAULT_MODEL
    return os.getenv("OPENAI_MODEL") or DEFAULT_MODEL


def build_llm(role: str = "reply", **kwargs) -> ChatOpenAI:
    """Build a ChatOpenAI client routed through OpenRouter when configured, else OpenAI."""
    model = get_model_name(role)
    # Chat Completions keeps msg.content as a plain str (Responses API returns a list of blocks).
    # Only attach reasoning_effort for models that support it so env rollback to gpt-4* stays safe.
    if "reasoning_effort" not in kwargs and "reasoning" not in kwargs:
        if model.split("/", 1)[-1].startswith(("gpt-5", "gpt-6", "o")):
            kwargs["reasoning_effort"] = os.getenv("OPENAI_REASONING_EFFORT") or DEFAULT_REASONING_EFFORT
    openrouter_key = os.getenv("OPENROUTER_API_KEY")
    if openrouter_key:
        return ChatOpenAI(
            model=model,
            api_key=openrouter_key,
            base_url=OPENROUTER_BASE_URL,
            **kwargs,
        )
    return ChatOpenAI(
        model=model,
        api_key=os.getenv("OPENAI_API_KEY"),
        **kwargs,
    )
