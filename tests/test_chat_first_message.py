"""Regressão: delay/perda da 1ª mensagem do chat (David 2026-12-23).

Causa: newConversation enviava a 1ª mensagem 60ms após navegar, mas
renderChat aguarda a API (>60ms) — sendChatMessage caía no vazio
(#messages inexistente) e retornava em silêncio; só a 2ª tentativa ia.
"""
from pathlib import Path

APP_JS = (Path(__file__).resolve().parent.parent / "frontend" / "app.js").read_text(encoding="utf-8")


def test_navigate_returns_render_promise():
    assert "return (renderers[view] || renderHome)()" in APP_JS


def test_first_message_waits_for_chat_render():
    assert 'await navigate("chat", { conversationId: conversation.id })' in APP_JS
    assert "setTimeout(() => sendChatMessage(firstMessage), 60)" not in APP_JS


def test_immediate_thinking_feedback_and_send_guard():
    assert "Pensando…" in APP_JS
    assert "state.chatSending" in APP_JS
    # bolha criada antes do fetch de streaming
    assert APP_JS.index("Pensando…") < APP_JS.index("/stream`")


def test_enter_ignores_ime_composition():
    assert APP_JS.count("!e.isComposing") >= 2


def test_imds_token_warmed_at_startup():
    main = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(encoding="utf-8")
    ai = (Path(__file__).resolve().parent.parent / "app" / "services" / "ai.py").read_text(encoding="utf-8")
    assert "warm_auth" in ai and "await ai_service.warm_auth(settings)" in main
