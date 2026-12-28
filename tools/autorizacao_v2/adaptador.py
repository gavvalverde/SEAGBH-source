"""Autoriza uma migração de laboratório, sem emitir ou assinar licenças."""
from dataclasses import dataclass, field
from datetime import date
from secrets import token_hex
from threading import Lock

from tools.reconciliacao.modelo import ErroReconciliacao

from .protocolo import MAX_DESAFIO, MAX_TEMPO, Recusa, exigir, identificador, inteiro

_EPOCA = date(1970, 1, 1)


@dataclass(frozen=True)
class Desafio:
    licenca: str
    instalacao: str
    iniciado_em: int
    nonce: str = field(repr=False)


@dataclass(frozen=True)
class MigracaoAutorizada:
    decisao: str = field(repr=False)
    revisao_lote: int
    revisao_remota: int
    evidencia_sha256: str = field(repr=False)


def _segundos(dia):
    return (date.fromisoformat(dia) - _EPOCA).days * 86_400


def _vinculo(evidencia, caso):
    local = caso.locais[0][1]
    remoto, = caso.remotos
    return {
        "licenca": caso.id, "instalacao": remoto.instalacao, "plano": local["plano"],
        "direitos": ["equipalvo:uso"], "inicio": _segundos(local["emissao"]),
        "fim": _segundos(local["expira"]), "revisao_lote": evidencia.revisao,
        "revisao_remota": evidencia.snapshot.revisao, "evidencia_sha256": caso.evidencia_sha256,
    }


class AdaptadorMigracao:
    """Recebe instalação de um contexto confiável simulado, fora do candidato."""

    def __init__(self, verificador, estado, reconciliacao, historico, *, instalacao):
        exigir(identificador(instalacao), "instalacao_invalida")
        self._verificador = verificador
        self._estado = estado
        self._reconciliacao = reconciliacao
        self._historico = historico
        self._instalacao = instalacao

    def iniciar(self, licenca, *, agora):
        exigir(identificador(licenca) and inteiro(agora, MAX_TEMPO), "contexto_invalido")
        return _Tentativa(self, Desafio(licenca, self._instalacao, agora, token_hex(32)))

    def _validar_resposta(self, envelope, tipo, desafio, agora):
        exigir(envelope is not None, "autoridade_indisponivel")
        verificacao = self._verificador.verificar(
            envelope, tipo=tipo, agora=agora, instalacao=desafio.instalacao,
        )
        exigir(verificacao["fatos"]["licenca"] == desafio.licenca and
               verificacao["desafio"] == desafio.nonce and
               verificacao["emitida_em"] >= desafio.iniciado_em, "desafio_divergente")
        return verificacao

    def _autorizar(self, desafio, *, checkpoint, aprovacao, snapshot, agora):
        exigir(inteiro(agora, MAX_TEMPO) and 0 <= agora - desafio.iniciado_em < MAX_DESAFIO,
               "desafio_expirado")
        cp = self._validar_resposta(checkpoint, "revogacao", desafio, agora)
        # A negativa autenticada sobrevive à rejeição ou ausência da aprovação.
        estado = self._estado._registrar_checkpoint_verificado(cp)
        exigir(estado == "ativo", "licenca_bloqueada")
        autorizacao = self._validar_resposta(aprovacao, "autorizacao", desafio, agora)
        try:
            consulta = self._reconciliacao.candidato_atual(
                self._historico, snapshot, lid=desafio.licenca, agora=agora,
            )
            with consulta as (evidencia, caso):
                fatos = _vinculo(evidencia, caso)
                exigir(fatos == cp["fatos"] == autorizacao["fatos"], "fatos_divergentes")
                exigir(fatos["inicio"] <= agora < fatos["fim"], "direito_fora_da_validade")
                # Se outra tentativa registrou estado novo, a confirmação falha.
                self._estado._consumir_autorizacao_verificada(cp, autorizacao)
        except ErroReconciliacao as erro:
            raise Recusa(erro.args[0]) from None
        return MigracaoAutorizada(
            autorizacao["decisao"], fatos["revisao_lote"], fatos["revisao_remota"],
            fatos["evidencia_sha256"],
        )


class _Tentativa:
    def __init__(self, adaptador, desafio):
        self._adaptador = adaptador
        self._desafio = desafio
        self._guarda = Lock()
        self._usada = False

    @property
    def desafio(self):
        return self._desafio

    def autorizar(self, *, checkpoint, aprovacao, snapshot, agora):
        with self._guarda:
            exigir(not self._usada, "tentativa_reutilizada")
            self._usada = True
        return self._adaptador._autorizar(
            self._desafio, checkpoint=checkpoint, aprovacao=aprovacao, snapshot=snapshot, agora=agora,
        )
