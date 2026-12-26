"""TTS neural local: Kokoro > Piper > SAPI (fallback rotulado).

DUBLÊ ROTULADO: o pacote kokoro-onnx e o modelo de ~310 MB não estão
nesta máquina; um módulo falso ``kokoro_onnx`` (classe ``Kokoro``
devolvendo amostras senoidais) prova seleção de provedor, voz pt-BR,
fatiamento, WAV e fallback. Nenhum teste aqui afirma síntese neural
real — isso é o smoke test do Install-VoicePremium.ps1 na VM.
"""
import io
import math
import sys
import types
import wave
from pathlib import Path

import pytest

from app.services import media as media_service

REPO = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = REPO / "infrastructure" / "windows" / "Install-TtsNeural.ps1"

TTS_ENV = (
    "PANDORA_TTS_PROVIDER", "PANDORA_TTS_TOOLCHAIN_DIR",
    "PANDORA_KOKORO_MODEL", "PANDORA_KOKORO_VOICES",
    "PANDORA_KOKORO_VOICE", "PANDORA_PIPER_PATH", "PANDORA_PIPER_MODEL",
    "PANDORA_PIPER_VOICE", "PANDORA_SAPI_VOICE",
    "PANDORA_EDGE_TTS_PATH", "PANDORA_EDGE_TTS_VOICE",
)


@pytest.fixture(autouse=True)
def _clean_tts_env(monkeypatch):
    for name in TTS_ENV:
        monkeypatch.delenv(name, raising=False)
    media_service.reset_kokoro_engine_cache()
    yield
    media_service.reset_kokoro_engine_cache()


def _toolchain(tmp_path, *, kokoro=True, piper=True):
    """Layout idêntico ao do Install-VoicePremium.ps1 (arquivos vazios:
    só a descoberta é provada, nunca a síntese)."""
    root = tmp_path / "tts"
    if kokoro:
        (root / "kokoro").mkdir(parents=True)
        (root / "kokoro" / "kokoro-v1.0.onnx").write_bytes(b"onnx")
        (root / "kokoro" / "voices-v1.0.bin").write_bytes(b"voices")
    if piper:
        (root / "piper" / "voices").mkdir(parents=True)
        (root / "piper" / "piper.exe").write_bytes(b"MZ")
        for voice in ("pt_BR-faber-medium", "pt_BR-jeff-medium"):
            model = root / "piper" / "voices" / f"{voice}.onnx"
            model.write_bytes(b"onnx")
            Path(str(model) + ".json").write_text("{}", encoding="utf-8")
    return root


def _install_fake_kokoro(monkeypatch, *, fail=False):
    """DUBLÊ: módulo kokoro_onnx falso, rotulado, sem modelo real."""
    calls = []

    class FakeKokoro:
        def __init__(self, model, voices):
            calls.append(("init", model, voices))

        def create(self, text, voice="pf_dora", speed=1.0, lang="pt-br"):
            calls.append(("create", text, voice, speed, lang))
            if fail:
                raise RuntimeError("dublê: falha forçada do Kokoro")
            samples = [0.3 * math.sin(i / 10) for i in range(2400)]
            return samples, 24000

    module = types.ModuleType("kokoro_onnx")
    module.Kokoro = FakeKokoro
    monkeypatch.setitem(sys.modules, "kokoro_onnx", module)
    monkeypatch.setattr(media_service, "_kokoro_package_available",
                        lambda: True)
    return calls


def _fake_wav():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\x00\x00" * 2205)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Seleção de provedor (auto: kokoro > piper > sapi)
# ---------------------------------------------------------------------------

def test_auto_prefere_kokoro_depois_piper_depois_sapi(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    monkeypatch.setattr(media_service, "_kokoro_package_available",
                        lambda: True)
    monkeypatch.setattr(media_service, "_sapi_available", lambda: True)
    assert media_service.tts_providers_detected() == [
        "kokoro", "piper", "sapi"]
    assert media_service.tts_provider() == ("kokoro", "")

    # Sem o pacote kokoro-onnx, Kokoro não é detectado (arquivo sozinho
    # não basta) e o Piper neural assume — SAPI continua por último.
    monkeypatch.setattr(media_service, "_kokoro_package_available",
                        lambda: False)
    assert media_service.tts_providers_detected() == ["piper", "sapi"]
    assert media_service.tts_provider() == ("piper", "")

    root2 = _toolchain(tmp_path / "so-sapi", kokoro=False, piper=False)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root2))
    assert media_service.tts_provider() == ("sapi", "")

    monkeypatch.setattr(media_service, "_sapi_available", lambda: False)
    provider, reason = media_service.tts_provider()
    assert provider is None
    assert "Install-VoicePremium.ps1" in reason
    assert "speechSynthesis" in reason


def test_piper_descoberto_exige_json_ao_lado(tmp_path, monkeypatch):
    root = _toolchain(tmp_path, kokoro=False)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    binary, model = media_service._piper()
    assert binary.endswith("piper.exe")
    assert model.endswith("pt_BR-faber-medium.onnx")
    # Sem .onnx.json o binário falharia: faber sai, jeff (com json) entra.
    Path(model + ".json").unlink()
    assert media_service._piper()[1].endswith("pt_BR-jeff-medium.onnx")
    Path(media_service._piper()[1] + ".json").unlink()
    assert media_service._piper() is None


def test_env_explicito_quebrado_nao_cai_para_toolchain(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    monkeypatch.setattr(media_service, "_kokoro_package_available",
                        lambda: True)
    monkeypatch.setenv("PANDORA_KOKORO_MODEL", "/nao/existe/kokoro.onnx")
    monkeypatch.setenv("PANDORA_TTS_PROVIDER", "kokoro")
    provider, reason = media_service.tts_provider()
    assert provider is None
    assert "PANDORA_KOKORO_MODEL" in reason

    monkeypatch.delenv("PANDORA_KOKORO_MODEL")
    monkeypatch.setenv("PANDORA_PIPER_MODEL", "/nao/existe/voz.onnx")
    monkeypatch.setenv("PANDORA_TTS_PROVIDER", "piper")
    provider, reason = media_service.tts_provider()
    assert provider is None
    assert "PANDORA_PIPER_MODEL" in reason


def test_env_override_kokoro_e_voz(tmp_path, monkeypatch):
    model = tmp_path / "meu-kokoro.onnx"
    voices = tmp_path / "minhas-vozes.bin"
    model.write_bytes(b"x")
    voices.write_bytes(b"x")
    monkeypatch.setenv("PANDORA_KOKORO_MODEL", str(model))
    monkeypatch.setenv("PANDORA_KOKORO_VOICES", str(voices))
    monkeypatch.setenv("PANDORA_KOKORO_VOICE", "pm_alex")
    monkeypatch.setattr(media_service, "_kokoro_package_available",
                        lambda: True)
    assert media_service._kokoro() == (str(model), str(voices))
    assert media_service._tts_default_voice("kokoro") == "pm_alex"
    # Voz de outro provedor é ignorada, não quebra: volta ao env.
    assert media_service._kokoro_voice_and_lang(
        "Microsoft Maria Desktop", "pt-BR") == ("pm_alex", "pt-br")
    assert media_service._kokoro_voice_and_lang(
        "pf_dora", "pt-BR") == ("pf_dora", "pt-br")
    monkeypatch.delenv("PANDORA_KOKORO_VOICE")
    assert media_service._kokoro_voice_and_lang("", "en-US") == (
        "af_heart", "en-us")


# ---------------------------------------------------------------------------
# Síntese com dublê rotulado + fallback rotulado
# ---------------------------------------------------------------------------

def test_sintese_kokoro_com_duble_rotulado(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    calls = _install_fake_kokoro(monkeypatch)
    result = media_service.synthesize_tts(
        "Olá, eu sou a Pandora Astra.", rate=2)
    assert result["provider"] == "kokoro"
    assert result["voice"] == "pf_dora"
    assert result["quality"] == "neural-alta"
    assert result["local"] is True
    assert result["fallback_reason"] is None
    assert result["wav"][:4] == b"RIFF"
    assert result["duration_seconds"] == pytest.approx(0.1, abs=0.01)
    create = [c for c in calls if c[0] == "create"][0]
    assert create[2:] == ("pf_dora", 1.2, "pt-br")  # rate 2 → speed 1.2
    # Motor em cache: segunda síntese não recarrega o modelo.
    media_service.synthesize_tts("De novo.")
    assert len([c for c in calls if c[0] == "init"]) == 1


def test_fallback_rotulado_kokoro_falha_piper_assume(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    _install_fake_kokoro(monkeypatch, fail=True)
    monkeypatch.setattr(
        media_service, "_tts_piper",
        lambda text, voice, rate, lang: (_fake_wav(),
                                         "pt_BR-faber-medium"))
    result = media_service.synthesize_tts("Teste de fallback.")
    assert result["provider"] == "piper"
    assert result["quality"] == "neural"
    assert result["attempted_providers"] == ["kokoro", "piper"]
    assert "kokoro" in result["fallback_reason"]
    assert "fallback" in result["fallback_reason"]


def test_fallback_ate_sapi_e_rotulado_basico(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    _install_fake_kokoro(monkeypatch, fail=True)
    monkeypatch.setattr(media_service, "_sapi_available", lambda: True)

    def fail_piper(text, voice, rate, lang):
        raise media_service.MediaError("dublê: Piper falhou")

    monkeypatch.setattr(media_service, "_tts_piper", fail_piper)
    monkeypatch.setattr(
        media_service, "_tts_sapi",
        lambda text, voice, rate, lang: (_fake_wav(), "Microsoft Maria"))
    result = media_service.synthesize_tts("Teste até o SAPI.")
    assert result["provider"] == "sapi"
    assert result["quality"] == "basica-fallback"
    assert "básica" in result["quality_label"].lower()
    assert result["attempted_providers"] == ["kokoro", "piper", "sapi"]
    assert result["fallback_reason"]


def test_provedor_explicito_nao_tem_fallback(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    monkeypatch.setenv("PANDORA_TTS_PROVIDER", "kokoro")
    _install_fake_kokoro(monkeypatch, fail=True)
    with pytest.raises(media_service.MediaError, match="Kokoro falhou"):
        media_service.synthesize_tts("Sem fallback silencioso.")


def test_texto_longo_e_fatiado_para_o_kokoro(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    calls = _install_fake_kokoro(monkeypatch)
    text = " ".join(f"Frase número {i} da narração." for i in range(40))
    result = media_service.synthesize_tts(text)
    creates = [c for c in calls if c[0] == "create"]
    assert len(creates) > 1
    assert all(len(c[1]) <= 280 for c in creates)
    assert result["duration_seconds"] > len(creates) * 0.1  # + respiros


def test_piper_voz_jeff_selecionavel(tmp_path, monkeypatch):
    root = _toolchain(tmp_path, kokoro=False)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    _, model = media_service._piper()
    assert media_service._piper_model_for_voice(
        model, "jeff").endswith("pt_BR-jeff-medium.onnx")
    assert media_service._piper_model_for_voice(
        model, "voz-inexistente") == model


# ---------------------------------------------------------------------------
# Capabilities honestas + script de instalação
# ---------------------------------------------------------------------------

def test_capabilities_declaram_qualidade_e_cadeia(tmp_path, monkeypatch):
    root = _toolchain(tmp_path)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root))
    monkeypatch.setattr(media_service, "_kokoro_package_available",
                        lambda: True)
    monkeypatch.setattr(media_service, "_sapi_available", lambda: True)
    tts = media_service.capabilities()["tts"]
    assert tts["provider"] == "kokoro"
    assert tts["quality"] == "neural-alta"
    assert tts["voice"] == "pf_dora"
    assert tts["neural_available"] is True
    assert tts["providers_detected"] == ["kokoro", "piper", "sapi"]
    assert tts["fallback_chain"] == ["kokoro", "piper", "chatterbox", "sapi"]
    assert "Install-VoicePremium" in tts["install_hint"]

    # Só SAPI: qualidade básica declarada, nunca "neural".
    root2 = _toolchain(tmp_path / "vazio", kokoro=False, piper=False)
    monkeypatch.setenv("PANDORA_TTS_TOOLCHAIN_DIR", str(root2))
    tts = media_service.capabilities()["tts"]
    assert tts["provider"] == "sapi"
    assert tts["quality"] == "basica-fallback"
    assert tts["neural_available"] is False
    assert "Install-VoicePremium.ps1" in tts["quality_note"]
    assert tts["install_hint"]


def test_script_instalacao_urls_oficiais_e_layout():
    script = INSTALL_SCRIPT.read_text(encoding="utf-8")
    # URLs oficiais de download (Kokoro, Piper, vozes pt-BR).
    assert ("https://github.com/thewh1teagle/kokoro-onnx/releases/"
            "download/model-files-v1.0") in script
    assert "kokoro-v1.0.onnx" in script
    assert "voices-v1.0.bin" in script
    assert ("https://github.com/rhasspy/piper/releases/download/"
            "2023.11.14-2/piper_windows_amd64.zip") in script
    assert ("https://huggingface.co/rhasspy/piper-voices/resolve/main/"
            "pt/pt_BR") in script
    assert "pt_BR-faber-medium" in script
    assert "pt_BR-jeff-medium" in script
    assert "kokoro-onnx==0.6.1" in script
    # Layout que a descoberta do serviço espera + licenças + sem segredo.
    assert r"toolchain\tts" in script
    assert "Apache-2.0" in script and "MIT" in script
    for forbidden in ("api_key", "apikey", "password", "secret", "token"):
        assert forbidden not in script.lower()
