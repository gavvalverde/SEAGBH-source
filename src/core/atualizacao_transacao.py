"""K70-U2C1: modelo puro de transação; não autentica, persiste ou instala."""
from dataclasses import dataclass
from enum import Enum
import re

from .atualizacao_autenticidade import (
    AlvoCandidato, PisoAtualizacao, avaliar_contrato, _caminho_alvo,
    _inteiro, _MAX_ARQUIVO,
)


class ErroTransacaoAtualizacao(ValueError):
    """Falha fechada, sem dados recebidos nas mensagens."""


@dataclass(frozen=True, slots=True)
class IdentidadeBytes:
    comprimento: int
    sha256: str

    def __post_init__(self):
        if (not _inteiro(self.comprimento, 1, _MAX_ARQUIVO)
                or type(self.sha256) is not str
                or re.fullmatch(r"[0-9a-f]{64}", self.sha256) is None):
            raise ErroTransacaoAtualizacao("identidade_bytes")


@dataclass(frozen=True, slots=True)
class RegistroTransacao:
    identificador: str
    piso_anterior: PisoAtualizacao
    anterior: IdentidadeBytes
    candidato: AlvoCandidato

    def __post_init__(self):
        if (type(self.identificador) is not str
                or re.fullmatch(r"[0-9a-f]{32}", self.identificador) is None
                or self.identificador == "0" * 32
                or type(self.piso_anterior) is not PisoAtualizacao
                or type(self.anterior) is not IdentidadeBytes
                or type(self.candidato) is not AlvoCandidato):
            raise ErroTransacaoAtualizacao("registro")
        alvo = self.candidato
        escopo = self.piso_anterior.escopo
        avaliar_contrato(
            escopo=escopo, piso=self.piso_anterior, caminho_esperado=alvo.caminho,
            caminho=alvo.caminho, comprimento=alvo.comprimento, sha256=alvo.sha256,
            custom=dict(produto=escopo.produto, canal=escopo.canal,
                        plataforma=escopo.plataforma, arquitetura=escopo.arquitetura,
                        sequencia=alvo.sequencia),
        )
        if alvo.escopo != escopo or alvo.sha256 == self.anterior.sha256:
            raise ErroTransacaoAtualizacao("registro")

    @property
    def novo(self):
        return IdentidadeBytes(self.candidato.comprimento, self.candidato.sha256)


@dataclass(frozen=True, slots=True)
class EstadoTransacao:
    piso: PisoAtualizacao
    caminho: str
    instalado: IdentidadeBytes
    pendente: RegistroTransacao | None = None

    def __post_init__(self):
        if (type(self.piso) is not PisoAtualizacao or not _caminho_alvo(self.caminho)
                or type(self.instalado) is not IdentidadeBytes):
            raise ErroTransacaoAtualizacao("estado")
        t = self.pendente
        if t is not None and (type(t) is not RegistroTransacao
                or t.candidato.escopo != self.piso.escopo
                or t.candidato.sequencia != self.piso.sequencia
                or t.candidato.caminho != self.caminho or t.anterior != self.instalado):
            raise ErroTransacaoAtualizacao("estado")


@dataclass(frozen=True, slots=True)
class ObservacaoArquivos:
    """None significa ausência constatada, nunca falha de leitura ou de hash."""

    instalado: IdentidadeBytes | None
    backup: IdentidadeBytes | None
    snapshot: IdentidadeBytes | None

    def __post_init__(self):
        if any(v is not None and type(v) is not IdentidadeBytes
               for v in (self.instalado, self.backup, self.snapshot)):
            raise ErroTransacaoAtualizacao("observacao")


class Recuperacao(Enum):
    REPETIR_MESMA = "repetir_mesma"
    ANTERIOR_PRESENTE = "anterior_presente"
    CANDIDATO_PRESENTE = "candidato_presente"
    RESTAURAR_ANTERIOR = "restaurar_anterior"
    INTERVENCAO = "intervencao"


def preparar(estado, identificador, candidato):
    """Propõe estado a gravar atomicamente ANTES de qualquer troca.

    O chamador confiável deve ter autenticado e verificado os bytes; este
    modelo não prova isso. Não usar o resultado antes do commit durável.
    """
    if type(estado) is not EstadoTransacao or estado.pendente is not None:
        raise ErroTransacaoAtualizacao("estado_ou_transacao_pendente")
    t = RegistroTransacao(identificador, estado.piso, estado.instalado, candidato)
    if t.candidato.caminho != estado.caminho:
        raise ErroTransacaoAtualizacao("alvo")
    return EstadoTransacao(PisoAtualizacao(estado.piso.escopo, candidato.sequencia),
                           estado.caminho, estado.instalado, t)


def _conferir(estado, registro, observacao):
    if (type(estado) is not EstadoTransacao or type(registro) is not RegistroTransacao
            or estado.pendente != registro or type(observacao) is not ObservacaoArquivos):
        raise ErroTransacaoAtualizacao("transacao_ou_observacao")


def avaliar_recuperacao(estado, registro, observacao):
    """Classifica fatos; nunca concede permissão de instalar ou restaurar."""
    _conferir(estado, registro, observacao)
    a, n = registro.anterior, registro.novo
    o = observacao
    if o.backup not in (None, a) or o.snapshot not in (None, n):
        return Recuperacao.INTERVENCAO
    if o.instalado == a:
        return Recuperacao.REPETIR_MESMA if o.snapshot == n else Recuperacao.ANTERIOR_PRESENTE
    if o.instalado == n and o.backup == a:
        return Recuperacao.CANDIDATO_PRESENTE
    if o.instalado is None and o.backup == a:
        return Recuperacao.RESTAURAR_ANTERIOR
    return Recuperacao.INTERVENCAO


def encerrar(estado, registro, observacao, *, confirmar_candidato):
    """Propõe encerramento após verificação externa, mantendo o piso elevado."""
    if type(confirmar_candidato) is not bool:
        raise ErroTransacaoAtualizacao("resultado")
    acao = avaliar_recuperacao(estado, registro, observacao)
    if confirmar_candidato and acao is Recuperacao.CANDIDATO_PRESENTE:
        instalado = registro.novo
    elif not confirmar_candidato and acao in (Recuperacao.ANTERIOR_PRESENTE,
                                              Recuperacao.REPETIR_MESMA):
        instalado = registro.anterior
    else:
        raise ErroTransacaoAtualizacao("recuperacao_nao_confirmada")
    return EstadoTransacao(estado.piso, estado.caminho, instalado)
