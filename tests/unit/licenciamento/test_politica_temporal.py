"""SEG-02A: regressões determinísticas com persistência real e rede simulada."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
import src.core.licenca as lic


class Relogio(datetime):
    instante = datetime(2026, 1, 10, 12)

    @classmethod
    def now(cls, tz=None):
        assert tz is None
        return cls.instante


@pytest.fixture
def contexto(lic_dir):
    Relogio.instante = datetime(2026, 1, 10, 12)
    with patch.object(lic, "datetime", Relogio), patch.object(
        lic, "urlopen", side_effect=AssertionError("Rede real proibida")
    ), patch.object(lic, "_firebase_get", return_value=(lic.FB_OK, {})) as remoto:
        chave = lic.gerar_chave("Cliente sintético", "vitalicio")
        assert lic.salvar_licenca(chave)
        yield chave, remoto


def offline(remoto):
    remoto.return_value = (lic.FB_ERROR, None)


def test_primeira_ativacao_exige_consulta(contexto):
    chave, remoto = contexto
    offline(remoto)
    assert lic.licenca_ativa()[0] is False
    assert lic.carregar_licenca()["ultima_verificacao"] is None
    remoto.return_value = (lic.FB_OK, {})
    assert lic.licenca_ativa()[0] is True


@pytest.mark.parametrize("segundos,valida", [(259199, True), (259200, False), (259201, False)])
def test_limite_offline(contexto, segundos, valida):
    _, remoto = contexto
    assert lic.licenca_ativa()[0]
    ultima = lic.carregar_licenca()["ultima_verificacao"]
    offline(remoto)
    Relogio.instante += timedelta(seconds=segundos)
    assert lic.licenca_ativa()[0] is valida
    assert lic.carregar_licenca()["ultima_verificacao"] == ultima


@pytest.mark.parametrize("segundos,valida", [(86399, True), (86400, False), (86401, False)])
def test_revogacao_persistida(contexto, segundos, valida):
    _, remoto = contexto
    inicio = Relogio.instante
    remoto.return_value = (lic.FB_OK, {"revoked_at": inicio.isoformat()})
    assert lic.licenca_ativa()[0]
    offline(remoto)
    Relogio.instante += timedelta(seconds=segundos)
    permitido, _, payload = lic.licenca_ativa()
    assert permitido is valida
    assert lic.carregar_licenca()["firebase"]["revoked_at"] == inicio.isoformat()
    if valida:
        assert payload["_alerta_revogacao"]["prazo_iso"] == (inicio + timedelta(hours=24)).isoformat()
    else:
        assert payload is None


@pytest.mark.parametrize("valor", [None, "", "inválida", 12, "2026-01-11T12:00:00", "2026-01-10T12:00:00+00:00"])
def test_ultima_verificacao_invalida(contexto, valor):
    _, remoto = contexto
    assert lic.licenca_ativa()[0]
    dados = lic.carregar_licenca()
    dados["ultima_verificacao"] = valor
    assert lic._salvar_dados_brutos(dados)
    offline(remoto)
    assert lic.licenca_ativa()[0] is False


def test_regressao_apos_uso_offline(contexto):
    _, remoto = contexto
    assert lic.licenca_ativa()[0]
    offline(remoto)
    Relogio.instante += timedelta(hours=10)
    assert lic.licenca_ativa()[0]
    Relogio.instante -= timedelta(hours=1)
    assert lic.licenca_ativa()[0] is False


def test_repetir_chave_nao_renova(contexto):
    chave, remoto = contexto
    assert lic.licenca_ativa()[0]
    ultima = lic.carregar_licenca()["ultima_verificacao"]
    offline(remoto)
    Relogio.instante += timedelta(hours=73)
    assert lic.salvar_licenca(chave)
    assert lic.carregar_licenca()["ultima_verificacao"] == ultima
    assert lic.licenca_ativa()[0] is False


def test_reativacao_remota_legitima(contexto):
    _, remoto = contexto
    remoto.return_value = (lic.FB_OK, {"revoked_at": Relogio.instante.isoformat()})
    assert lic.licenca_ativa()[0]
    offline(remoto)
    Relogio.instante += timedelta(hours=25)
    assert lic.licenca_ativa()[0] is False
    remoto.return_value = (lic.FB_OK, {})
    permitido, _, payload = lic.licenca_ativa()
    assert permitido
    assert "_alerta_revogacao" not in payload


def test_falha_persistencia_bloqueia(contexto):
    _, remoto = contexto
    assert lic.licenca_ativa()[0]
    offline(remoto)
    with patch.object(lic, "_salvar_dados_brutos", return_value=False):
        assert lic.licenca_ativa()[0] is False


@pytest.mark.parametrize("valor", ["", False, 12, "2026-01-11T12:00:00", "2026-01-10T12:00:00+00:00"])
def test_revogacao_remota_invalida(contexto, valor):
    _, remoto = contexto
    remoto.return_value = (lic.FB_OK, {"revoked_at": valor})
    assert lic.licenca_ativa()[0] is False


@pytest.mark.parametrize("revogada", [False, True])
def test_consulta_positiva_nao_reduz_piso(contexto, revogada):
    _, remoto = contexto
    assert lic.licenca_ativa()[0]
    offline(remoto)
    Relogio.instante += timedelta(hours=10)
    assert lic.licenca_ativa()[0]
    anterior = lic.carregar_licenca()
    Relogio.instante -= timedelta(hours=1)
    remoto.return_value = (lic.FB_OK, {
        "revoked_at": Relogio.instante.isoformat()
    } if revogada else {})
    assert lic.licenca_ativa()[0] is False
    assert lic.carregar_licenca() == anterior
    offline(remoto)
    assert lic.licenca_ativa()[0] is False
    Relogio.instante += timedelta(hours=1)
    remoto.return_value = (lic.FB_OK, {})
    assert lic.licenca_ativa()[0] is True
