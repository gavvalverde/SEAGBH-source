"""K70-U2C3A: compara marcos; não autentica nem avança uma âncora."""
from dataclasses import dataclass
from enum import Enum
import re

from .atualizacao_autenticidade import PisoAtualizacao, _caminho_alvo, _inteiro


class ErroAncoraAtualizacao(ValueError):
    """Entrada inválida; nenhuma autorização operacional."""


def _hex(valor, tamanho):
    return type(valor) is str and re.fullmatch(rf"[0-9a-f]{{{tamanho}}}", valor) is not None


@dataclass(frozen=True, slots=True)
class MarcoDiario:
    revisao: int
    piso: PisoAtualizacao
    caminho: str
    sha256_historico: str

    def __post_init__(self):
        if (not _inteiro(self.revisao, 0, 2**63 - 1)
                or type(self.piso) is not PisoAtualizacao or not _caminho_alvo(self.caminho)
                or not _hex(self.sha256_historico, 64)):
            raise ErroAncoraAtualizacao("marco")


@dataclass(frozen=True, slots=True)
class AncoraObservada:
    inscricao: str
    marco: MarcoDiario

    def __post_init__(self):
        if (not _hex(self.inscricao, 32) or self.inscricao == "0" * 32
                or type(self.marco) is not MarcoDiario):
            raise ErroAncoraAtualizacao("ancora")


class ComparacaoAncora(Enum):
    COINCIDENTE = "coincidente"
    INDISPONIVEL = "indisponivel"
    VINCULO_DIVERGENTE = "vinculo_divergente"
    LOCAL_ANTERIOR = "local_anterior"
    LOCAL_ADIANTADO = "local_adiantado"
    HISTORICO_DIVERGENTE = "historico_divergente"


def comparar_ancora(inscricao_esperada, local, externa):
    """Compara dados, não provas. COINCIDENTE não autoriza instalação.

    O vínculo esperado deve vir de autoridade independente do disco restaurável.
    A observação externa deve ser atual, autenticada e obtida sob exclusão do
    ciclo completo. None significa indisponibilidade, nunca novo bootstrap.
    Não aceitar automaticamente nem avançar qualquer marco divergente.
    """
    if (not _hex(inscricao_esperada, 32) or inscricao_esperada == "0" * 32
            or type(local) is not MarcoDiario
            or (externa is not None and type(externa) is not AncoraObservada)):
        raise ErroAncoraAtualizacao("entrada")
    c = ComparacaoAncora
    if externa is None:
        return c.INDISPONIVEL
    outro = externa.marco
    if (externa.inscricao != inscricao_esperada or outro.piso.escopo != local.piso.escopo
            or outro.caminho != local.caminho):
        return c.VINCULO_DIVERGENTE
    if local.revisao < outro.revisao:
        return c.LOCAL_ANTERIOR
    if local.revisao > outro.revisao:
        return c.LOCAL_ADIANTADO
    return c.COINCIDENTE if local == outro else c.HISTORICO_DIVERGENTE
