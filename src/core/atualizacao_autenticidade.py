"""K70-U2A: contrato de alvo e anti-replay, sem autenticação ou instalação."""
from dataclasses import dataclass
import re

_MAX_ARQUIVO = 1024 * 1024 * 1024
_MAX_SEQUENCIA = 2**63 - 1
_CAMPOS = frozenset({"produto", "canal", "plataforma", "arquitetura", "sequencia"})


class ErroContratoAtualizacao(ValueError):
    """Códigos estáveis, sem valores recebidos na mensagem."""


def _inteiro(valor, minimo, maximo):
    return type(valor) is int and minimo <= valor <= maximo


def _identificador(valor):
    return type(valor) is str and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", valor) is not None


def _caminho_alvo(valor):
    # Identidade lógica TUF; não é um caminho de instalação ou URL.
    return (type(valor) is str and 1 <= len(valor) <= 240
            and all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", parte)
                    and not parte.endswith(".") for parte in valor.split("/")))


@dataclass(frozen=True, slots=True)
class EscopoAtualizacao:
    produto: str
    canal: str
    plataforma: str
    arquitetura: str

    def __post_init__(self):
        if not all(_identificador(v) for v in (
                self.produto, self.canal, self.plataforma, self.arquitetura)):
            raise ErroContratoAtualizacao("escopo_local")


@dataclass(frozen=True, slots=True)
class PisoAtualizacao:
    escopo: EscopoAtualizacao
    sequencia: int

    def __post_init__(self):
        if (type(self.escopo) is not EscopoAtualizacao
                or not _inteiro(self.sequencia, 0, _MAX_SEQUENCIA)):
            raise ErroContratoAtualizacao("estado_local")


@dataclass(frozen=True, slots=True)
class AlvoCandidato:
    """Descrição de um alvo compatível; não representa prova de autenticidade."""

    escopo: EscopoAtualizacao
    caminho: str
    sequencia: int
    comprimento: int
    sha256: str


def avaliar_contrato(*, escopo: EscopoAtualizacao, caminho_esperado: str,
                     piso: PisoAtualizacao, caminho: str, comprimento: int,
                     sha256: str, custom: dict) -> AlvoCandidato:
    """Avalia campos de um alvo, sem I/O e sem modificar o piso.

    A futura integração deve obter os campos da mesma entrada TUF autenticada
    e o piso de armazenamento protegido. Esta função não verifica assinaturas,
    validade temporal, estado TUF, bytes ou Authenticode e não autoriza execução.
    """
    if type(escopo) is not EscopoAtualizacao or not _caminho_alvo(caminho_esperado):
        raise ErroContratoAtualizacao("escopo_local")
    if type(piso) is not PisoAtualizacao or piso.escopo != escopo:
        raise ErroContratoAtualizacao("estado_local")
    if not _caminho_alvo(caminho) or caminho != caminho_esperado:
        raise ErroContratoAtualizacao("alvo")
    if (not _inteiro(comprimento, 1, _MAX_ARQUIVO) or type(sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", sha256) is None):
        raise ErroContratoAtualizacao("integridade")
    if type(custom) is not dict or custom.keys() != _CAMPOS:
        raise ErroContratoAtualizacao("metadados")
    for campo in ("produto", "canal", "plataforma", "arquitetura"):
        valor = custom[campo]
        if not _identificador(valor) or valor != getattr(escopo, campo):
            raise ErroContratoAtualizacao("escopo")
    sequencia = custom["sequencia"]
    if not _inteiro(sequencia, 1, _MAX_SEQUENCIA):
        raise ErroContratoAtualizacao("sequencia")
    if sequencia <= piso.sequencia:
        raise ErroContratoAtualizacao("replay_ou_downgrade")
    return AlvoCandidato(escopo, caminho, sequencia, comprimento, sha256)
