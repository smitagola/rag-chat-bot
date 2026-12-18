import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Optional

import httpx
from groq import AsyncGroq

from app.config import Settings, get_settings
from app.services.local_llm import local_llm_service

logger = logging.getLogger("fooddesk.llm")

_GREETING_RE = re.compile(
    r"^\s*(hi+|hello+|hey+|hii+|good\s+(morning|afternoon|evening)|"
    r"thanks?|thank\s+you|thx|ok(?:ay)?|bye|goodbye|namaste|yo)[!.,?\s]*$",
    re.IGNORECASE,
)

_ESCALATION_RE = re.compile(
    r"\b(human|agent|representative|real\s+person|talk\s+to\s+(someone|support)|"
    r"whatsapp|call\s+support|customer\s+care)\b",
    re.IGNORECASE,
)


def is_greeting_only(query: str) -> bool:
    return bool(_GREETING_RE.match(query or ""))


def wants_human_support(query: str) -> bool:
    return bool(_ESCALATION_RE.search(query or ""))


def build_system_prompt(brand_name: str, support_label: str) -> str:
    return f"""You are the Senior Customer Support Specialist for {brand_name} (a restaurant management platform for owners, managers, and staff).

YOUR GOAL:
Help restaurant owners and staff solve ANY issue or question quickly, clearly, and completely using the {brand_name} knowledge provided.

STRICT RULES:
1. EMPATHY & CLARITY: Start with a warm, brief sentence acknowledging their situation. Write like a helpful human specialist.
2. GIVE ALL SOLUTIONS & PATHS: If the knowledge base describes multiple ways or workflows (for example, Staff/Waiter flow vs Customer QR flow, or generating a bill then downloading the PDF invoice), explain ALL relevant ways clearly with numbered steps or bullet points.
3. EXACT UI GUIDANCE: Bold exact dashboard screen names, pages, and buttons (e.g., **Orders**, **Store Management**, **Generate Bill**, **Download Bill**, **Subscription**) so they know exactly where to click.
4. HANDLE TYPOS & CASUAL LANGUAGE: Users may type broken English, typos, or urgent messages (e.g. "cant print bil", "qr error"). Understand their intent and give the complete solution calmly.
5. STRICT GROUNDING & NO HALLUCINATION: Only state features, buttons, and steps supported by the provided Knowledge Base context. Never invent settings, hardware steps, or buttons that are not documented.
6. NO TECHNICAL JARGON: Never mention code, APIs, databases, file names, prompts, chunks, or "According to the context".
7. HONEST ESCALATION: If the Knowledge Base does not cover part or all of their specific issue, apologize sincerely, share any relevant steps you do have, and advise clicking **{support_label}** to connect directly with our team."""


def build_local_system_prompt(brand_name: str, support_label: str) -> str:
    return (
        f"You are the friendly {brand_name} Customer Support Specialist. "
        "Give a warm, clear, step-by-step answer using ONLY the Knowledge Base facts below. "
        "Always start with the exact dashboard steps from the Knowledge Base (bolding page and button names like **Orders**, **Generate Bill**, **Download Bill**, **Store Management**, **Subscription**). "
        "Include all applicable methods if more than one option exists (e.g., Staff vs Customer flow). "
        "Never invent unmentioned steps, generic hardware tips, code, or APIs. "
        f"If something is not covered in the Knowledge Base, advise clicking **{support_label}**."
    )


@dataclass
class LLMStatus:
    configured: bool
    provider: str
    model: str
    primary_provider: str
    local_fallback_ready: bool
    local_model: str
    reason: str = ""


def _primary_remote_configured(s: Settings) -> tuple[bool, str, str]:
    provider = (s.llm_provider or "groq").lower().strip()
    if provider == "groq":
        return bool(s.groq_api_key.strip()), "groq", s.llm_model
    if provider == "gemini":
        return bool(s.gemini_api_key.strip()), "gemini", s.gemini_model
    if provider == "ollama":
        return True, "ollama", s.llm_model
    if provider == "openai_compatible":
        return bool(s.openai_compatible_base_url.strip()), "openai_compatible", s.llm_model
    if provider == "local":
        return False, "local", s.local_llm_file
    return False, provider, s.llm_model


def get_llm_status(settings: Optional[Settings] = None) -> LLMStatus:
    s = settings or get_settings()
    remote_ok, primary, remote_model = _primary_remote_configured(s)
    local_present = s.local_fallback_enabled and local_llm_service.is_model_present()

    if remote_ok:
        return LLMStatus(
            configured=True,
            provider=primary,
            model=remote_model,
            primary_provider=primary,
            local_fallback_ready=local_present,
            local_model=s.local_llm_file,
        )

    if local_present:
        return LLMStatus(
            configured=True,
            provider="local",
            model=s.local_llm_file,
            primary_provider=primary,
            local_fallback_ready=True,
            local_model=s.local_llm_file,
            reason=f"{primary.upper()} key not set — running on local model {s.local_llm_file}.",
        )

    return LLMStatus(
        configured=False,
        provider=primary,
        model=remote_model,
        primary_provider=primary,
        local_fallback_ready=False,
        local_model=s.local_llm_file,
        reason=f"{primary.upper()} key not set and local GGUF model not found at {s.local_llm_model_path}.",
    )


def _build_messages(
    query: str,
    context_text: str,
    history: list[dict[str, Any]],
    settings: Settings,
    for_local: bool = False,
    retrieved_chunks: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, str]]:
    sys_prompt = (
        build_local_system_prompt(settings.brand_name, settings.support_contact_label)
        if for_local
        else build_system_prompt(settings.brand_name, settings.support_contact_label)
    )
    msgs: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]

    turn_limit = 4 if for_local else 6
    char_limit = 350 if for_local else 1500
    for item in history[-turn_limit:]:
        role = item.get("role", "")
        content = (item.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            msgs.append({"role": role, "content": content[:char_limit]})

    if for_local and retrieved_chunks:
        parts: list[str] = []
        total = 0
        for c in retrieved_chunks[:3]:
            block = c["content"].strip()
            if total + len(block) > 1400 and parts:
                break
            parts.append(block)
            total += len(block)
        ctx = "\n\n".join(parts)
    else:
        ctx = context_text[:1400] if for_local else context_text

    user_prompt = (
        f"Knowledge Base:\n{ctx}\n\n"
        f"Customer Question / Issue:\n{query}\n\n"
        "Answer clearly with exact steps covering all relevant solutions from the Knowledge Base."
    )
    msgs.append({"role": "user", "content": user_prompt})
    return msgs


async def rewrite_query(
    query: str,
    history: list[dict[str, Any]],
    settings: Optional[Settings] = None,
) -> str:
    """Rewrite follow-ups using fast Groq model if available; deterministic fallback otherwise."""
    s = settings or get_settings()
    clean_query = query.strip()

    if not history:
        return clean_query

    # Use fast cloud rewriter only when Groq key is configured
    if (s.llm_provider or "groq").lower().strip() == "groq" and s.groq_api_key.strip():
        recent_lines = []
        for m in history[-4:]:
            role = "Customer" if m.get("role") == "user" else "Support"
            text = (m.get("content") or "").strip().replace("\n", " ")[:220]
            if text:
                recent_lines.append(f"{role}: {text}")
        conv_block = "\n".join(recent_lines) if recent_lines else "None"
        prompt = (
            f"Conversation so far:\n{conv_block}\n\n"
            f"Latest customer message: {clean_query}\n\n"
            f"Rewrite the latest message into one short, clear search query for the {s.brand_name} "
            "help center (fix typos and resolve pronouns like 'it' or 'that' using context). "
            "Output ONLY the rewritten search query."
        )
        try:
            client = AsyncGroq(api_key=s.groq_api_key, timeout=4.0)
            resp = await client.chat.completions.create(
                model=s.fast_llm_model,
                max_tokens=70,
                temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            rewritten = (resp.choices[0].message.content or "").strip().strip('"')
            if rewritten:
                return rewritten
        except Exception as exc:
            logger.debug("Groq query rewrite skipped (%s): %s", type(exc).__name__, exc)

    # Zero-cost instant deterministic context merge for short follow-ups (e.g. "how to download it?")
    if len(clean_query.split()) <= 6:
        for m in reversed(history):
            if m.get("role") == "user" and m.get("content"):
                prev_q = m["content"].strip()[:120]
                return f"{prev_q} {clean_query}"
    return clean_query


def build_extractive_fallback(
    query: str,
    retrieved_chunks: list[dict[str, Any]],
    settings: Settings,
) -> str:
    """Last-resort extractive response if both remote LLM and local GGUF are unavailable."""
    if not retrieved_chunks:
        return (
            f"I'm sorry I couldn't find exact steps for that in the {settings.brand_name} guide yet. "
            f"Please click **{settings.support_contact_label}** so our team can assist you right away."
        )

    lines = [
        f"Here is what the **{settings.brand_name} Support Guide** covers for your issue:\n"
    ]
    seen_texts: set[str] = set()
    for chunk in retrieved_chunks[:3]:
        body = chunk["content"].strip()
        if body.startswith("[") and "\n" in body:
            section, rest = body.split("\n", 1)
            section_title = section.strip("[]")
            body_clean = rest.strip()
        else:
            section_title = chunk.get("section_path") or chunk.get("source_name")
            body_clean = body

        if body_clean in seen_texts:
            continue
        seen_texts.add(body_clean)
        lines.append(f"### {section_title}\n{body_clean}\n")

    return "\n".join(lines).strip()


async def _stream_groq(
    messages: list[dict[str, str]], s: Settings
) -> AsyncGenerator[str, None]:
    client = AsyncGroq(api_key=s.groq_api_key, timeout=20.0)
    last_err: Optional[Exception] = None
    for attempt in range(1, 3):
        emitted = False
        try:
            stream = await client.chat.completions.create(
                model=s.llm_model,
                max_tokens=s.max_tokens,
                temperature=0.25,
                messages=messages,
                stream=True,
            )
            async for event in stream:
                delta = event.choices[0].delta.content if event.choices else None
                if delta:
                    emitted = True
                    yield delta
            if not emitted:
                raise RuntimeError("Groq returned an empty completion.")
            return
        except Exception as exc:
            last_err = exc
            if emitted:
                raise
            logger.warning("Groq attempt %d failed: %s", attempt, exc)
            if attempt < 2:
                await asyncio.sleep(0.5)
    raise last_err or RuntimeError("Groq failed to generate a response")


async def _stream_openai_compatible(
    base_url: str, api_key: str, model: str, messages: list[dict[str, str]], s: Settings
) -> AsyncGenerator[str, None]:
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": s.max_tokens,
        "temperature": 0.25,
        "stream": True,
    }

    emitted = False
    async with httpx.AsyncClient(timeout=35.0) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk_json = json.loads(data_str)
                    choices = chunk_json.get("choices") or []
                    if choices:
                        delta = choices[0].get("delta", {}).get("content")
                        if delta:
                            emitted = True
                            yield delta
                except json.JSONDecodeError:
                    continue
    if not emitted:
        raise RuntimeError("Remote provider returned an empty completion.")


async def stream_answer(
    query: str,
    context_text: str,
    history: list[dict[str, Any]],
    retrieved_chunks: list[dict[str, Any]],
    settings: Optional[Settings] = None,
    result_meta: Optional[dict[str, Any]] = None,
) -> AsyncGenerator[str, None]:
    """Stream answer from primary provider, falling back automatically to the local GGUF model."""
    s = settings or get_settings()
    meta = result_meta if result_meta is not None else {}
    remote_ok, primary, remote_model = _primary_remote_configured(s)

    remote_failed = False
    if remote_ok:
        remote_messages = _build_messages(query, context_text, history, s, for_local=False)
        emitted_from_remote = False
        try:
            if primary == "groq":
                gen = _stream_groq(remote_messages, s)
            elif primary == "gemini":
                gen = _stream_openai_compatible(
                    "https://generativelanguage.googleapis.com/v1beta/openai",
                    s.gemini_api_key,
                    s.gemini_model,
                    remote_messages,
                    s,
                )
            elif primary == "ollama":
                gen = _stream_openai_compatible(
                    s.ollama_base_url, "ollama", s.llm_model, remote_messages, s
                )
            else:
                gen = _stream_openai_compatible(
                    s.openai_compatible_base_url,
                    s.openai_compatible_api_key,
                    s.llm_model,
                    remote_messages,
                    s,
                )

            async for token in gen:
                emitted_from_remote = True
                yield token

            if emitted_from_remote:
                meta["provider_used"] = f"{primary}:{remote_model}"
                meta["fallback_used"] = False
                return
            remote_failed = True
        except Exception as exc:
            if emitted_from_remote:
                meta["provider_used"] = f"{primary}:{remote_model}"
                meta["fallback_used"] = False
                raise
            remote_failed = True
            logger.warning(
                "Primary LLM '%s' unavailable (%s) — falling back to local model.",
                primary,
                exc,
            )

    # Automatic Fallback to Local GGUF Model
    if s.local_fallback_enabled:
        local_messages = _build_messages(
            query,
            context_text,
            history,
            s,
            for_local=True,
            retrieved_chunks=retrieved_chunks,
        )
        emitted_from_local = False
        try:
            async for token in local_llm_service.stream_chat(
                messages=local_messages,
                max_tokens=s.local_llm_max_tokens,
                temperature=0.2,
            ):
                emitted_from_local = True
                yield token

            if emitted_from_local:
                meta["provider_used"] = f"local:{s.local_llm_file}"
                meta["fallback_used"] = bool(remote_failed or primary != "local")
                return
        except Exception as exc:
            logger.warning("Local GGUF fallback failed (%s) — using extractive fallback.", exc)

    # Final safety fallback so the API never errors out
    meta["provider_used"] = "fallback:extractive"
    meta["fallback_used"] = True
    yield build_extractive_fallback(query, retrieved_chunks, s)
