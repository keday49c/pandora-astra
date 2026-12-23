"""Contexto do chat: system prompt com estilo do modo e memórias do usuário.

Memórias são sempre criadas/editadas pelo próprio usuário (nada automático);
só as habilitadas entram, com teto de itens e caracteres.
"""
from __future__ import annotations

from .. import db
from .ai import IDENTITY_PROMPT, MODES, normalize_mode

MAX_MEMORY_ITEMS = 10
MAX_MEMORY_CHARS = 4000

# Identidade oficial definida em services/ai.py (Pandora Astra, plataforma
# do David, GPT-6.3 Astra via Microsoft Azure) — fonte única da verdade.
BASE_PROMPT = IDENTITY_PROMPT


def enabled_memories(user_id: int) -> list[str]:
    rows = db.query_all(
        "SELECT content FROM memories WHERE owner_id = ? AND enabled = 1"
        " ORDER BY updated_at DESC, id DESC LIMIT ?",
        (user_id, MAX_MEMORY_ITEMS),
    )
    items: list[str] = []
    total = 0
    for row in rows:
        content = row["content"].strip()
        if not content:
            continue
        if total + len(content) > MAX_MEMORY_CHARS:
            content = content[: MAX_MEMORY_CHARS - total].strip()
            if content:
                items.append(content)
            break
        items.append(content)
        total += len(content)
    return items


TONES = {
    "amigavel": "Tom amigável e acolhedor, sem exagero.",
    "direto": "Tom direto e objetivo; vá ao ponto.",
    "formal": "Tom formal e profissional.",
    "criativo": "Tom criativo, com ideias e exemplos vivos.",
    "tecnico": "Tom técnico e preciso, com termos corretos.",
}
LANGUAGES = {"pt-BR": "Responda em português brasileiro.",
             "en": "Respond in English.", "es": "Responde en español."}


def build_system_prompt(user_id: int, mode: str) -> str:
    parts = [BASE_PROMPT, MODES[normalize_mode(mode)]["style"]]
    try:
        prefs = db.query_one(
            "SELECT name,bio,language,ai_tone FROM users WHERE id=?", (user_id,))
    except Exception:
        prefs = None
    if prefs:
        pref_parts = [LANGUAGES.get(prefs["language"] or "pt-BR", LANGUAGES["pt-BR"]),
                      TONES.get(prefs["ai_tone"] or "amigavel", TONES["amigavel"])]
        if prefs["bio"]:
            pref_parts.append(f"Sobre o usuário (bio do perfil): {prefs['bio'][:500]}")
        parts.append("Preferências do perfil do usuário:\n" + "\n".join(pref_parts))
    memories = enabled_memories(user_id)
    if memories:
        listing = "\n".join(f"- {item}" for item in memories)
        parts.append(
            "Memórias que o usuário salvou sobre si/preferências "
            "(use apenas se forem relevantes; não as repita sem necessidade):\n"
            + listing
        )
    return "\n\n".join(parts)
