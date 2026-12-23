"""Modos Flash/Economy/Balanced/Pro/Ultra/Auto — payload real por modo.

Reasoning effort provado no deployment gpt-6.3-astra (2026-12-23, VM
Azure): aceitos low/medium/high/xhigh/max; "minimal" = HTTP 400;
sem enviar = medium. Estes testes travam o mapeamento modo -> payload
para nenhum modo voltar a ser decorativo.
"""
import pytest

from app.services import ai as ai_service
from tests.conftest import make_settings

# modo -> (reasoning.effort enviado ou None, max_output_tokens ou None)
EXPECTED = {
    "flash": ("low", 1024),
    "economy": ("low", 768),
    "balanced": ("medium", 4096),
    "pro": ("high", 8192),
    "ultra": ("max", 16384),
    "auto": (None, None),
}

HISTORY = [{"role": "user", "content": "Oi"}]


def _settings(tmp_path):
    return make_settings(
        tmp_path,
        azure_endpoint="https://exemplo.cognitiveservices.azure.com",
        azure_deployment="gpt-6.3-astra", azure_api_key="",
        azure_use_managed_identity=True, azure_api_version="",
    )


def test_todos_os_modos_existem_e_default_e_balanced():
    assert list(ai_service.MODES) == [
        "flash", "economy", "balanced", "pro", "ultra", "auto"]
    assert ai_service.DEFAULT_MODE == "balanced"
    assert ai_service.normalize_mode(None) == "balanced"
    assert ai_service.normalize_mode("") == "balanced"
    with pytest.raises(ValueError):
        ai_service.normalize_mode("turbo-inventado")


@pytest.mark.parametrize("mode", list(EXPECTED))
def test_payload_por_modo_effort_e_teto(tmp_path, mode):
    effort, max_tokens = EXPECTED[mode]
    payload = ai_service.build_payload(_settings(tmp_path), HISTORY, mode=mode)
    assert payload["model"] == "gpt-6.3-astra"
    assert payload["stream"] is True
    if effort is None:
        # auto: não envia reasoning — o modelo decide (padrão medium)
        assert "reasoning" not in payload
    else:
        assert payload["reasoning"] == {"effort": effort}
    if max_tokens is None:
        assert "max_output_tokens" not in payload
    else:
        assert payload["max_output_tokens"] == max_tokens


def test_nenhum_modo_usa_effort_recusado_pelo_deployment():
    # "minimal" foi recusado com HTTP 400 no gpt-6.3-astra (2026-12-23)
    aceitos = {"low", "medium", "high", "xhigh", "max"}
    for spec in ai_service.MODES.values():
        assert spec["reasoning_effort"] is None or spec["reasoning_effort"] in aceitos


def test_esforco_e_teto_crescem_com_o_modo():
    ordem = ["economy", "flash", "balanced", "pro", "ultra"]
    tetos = [ai_service.MODES[m]["max_output_tokens"] for m in ordem]
    assert tetos == sorted(tetos)
    rank = {"low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4}
    esforcos = [rank[ai_service.MODES[m]["reasoning_effort"]] for m in ordem]
    assert esforcos == sorted(esforcos)
    assert ai_service.MODES["ultra"]["reasoning_effort"] == "max"


def test_descricoes_honestas_citam_esforco_e_teto():
    for mode, (effort, max_tokens) in EXPECTED.items():
        desc = ai_service.MODES[mode]["description"]
        if effort is None:
            assert "modelo decide" in desc
        else:
            assert f"({effort})" in desc, (mode, desc)
            teto_fmt = f"{max_tokens:,}".replace(",", ".")
            assert teto_fmt in desc, (mode, desc)


def test_estilo_do_modo_entra_no_system_prompt(tmp_path):
    for mode in EXPECTED:
        payload = ai_service.build_payload(_settings(tmp_path), HISTORY, mode=mode)
        system = payload["input"][0]
        assert system["role"] == "system"
        assert ai_service.IDENTITY_ANSWER in system["content"]
        assert ai_service.MODES[mode]["style"] in system["content"]


def test_system_prompt_do_chamador_respeitado_mas_effort_aplicado(tmp_path):
    # services/context.py já monta identidade + estilo; build_payload não
    # duplica system, mas effort/teto do modo continuam valendo.
    history = [{"role": "system", "content": "system do chamador"},
               {"role": "user", "content": "Oi"}]
    payload = ai_service.build_payload(_settings(tmp_path), history, mode="pro")
    assert payload["input"][0]["content"] == "system do chamador"
    assert payload["reasoning"] == {"effort": "high"}
    assert payload["max_output_tokens"] == 8192
    # histórico original não é mutado
    assert history[0]["content"] == "system do chamador"


def test_usage_extrai_reasoning_tokens_reais():
    event = {"response": {"usage": {
        "input_tokens": 25, "output_tokens": 27, "total_tokens": 52,
        "output_tokens_details": {"reasoning_tokens": 20}}}}
    assert ai_service._extract_usage(event) == {
        "input_tokens": 25, "output_tokens": 27, "total_tokens": 52,
        "reasoning_tokens": 20}
    # sem details: reasoning_tokens None, nunca inventado
    sem = {"response": {"usage": {
        "input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}}
    assert ai_service._extract_usage(sem)["reasoning_tokens"] is None
    assert ai_service._extract_usage({}) is None
