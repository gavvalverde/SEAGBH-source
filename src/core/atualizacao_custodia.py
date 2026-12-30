"""K70-U2C3B4: custodia experimental; nunca abre SQLite ou recupera originais."""
from dataclasses import dataclass
from struct import Struct

from . import atualizacao_trava as trava
from .atualizacao_ancora import _hex
from .atualizacao_armazenamento import IdentidadeArmazenamento
from .atualizacao_autenticidade import EscopoAtualizacao, _caminho_alvo, _inteiro
from .atualizacao_captura import CapturaDiario, _capturar, _conferir, _LIMITE
from .atualizacao_recuperacao_diario import vincular_captura

_CAB = Struct(">8sQII")
_MAGIC = b"EQCAP001"
_MAX = _CAB.size + 2 * _LIMITE


@dataclass(frozen=True, slots=True)
class ReciboCustodia:
    sha256_evidencia: str
    id_arquivo: int

    def __post_init__(self):
        if not _hex(self.sha256_evidencia, 64) or not _inteiro(self.id_arquivo, 1, 2**64 - 1):
            raise ValueError("recibo_custodia")


def _contexto(inscricao, identidade_esperada, escopo, caminho):
    if (not _hex(inscricao, 32) or inscricao == "0" * 32
            or type(identidade_esperada) is not IdentidadeArmazenamento
            or type(escopo) is not EscopoAtualizacao or not _caminho_alvo(caminho)):
        raise ValueError("contexto_custodia")
    return dict(inscricao=inscricao, identidade_esperada=identidade_esperada,
                escopo=escopo, caminho=caminho)


def _cadeia_conferida(cadeia, identidade):
    if cadeia[1:] != (identidade.nome, identidade.sid, identidade.volume,
                      identidade.diretorio, identidade.trava):
        raise trava.ErroTravaAtualizacao("vinculo_custodia")


def _nome(nome, digest):
    return nome + "\\evidencia-" + digest + ".bin"


def _decodificar(dados, contexto, recibo):
    if type(dados) is not bytes or not _CAB.size <= len(dados) <= _MAX:
        raise ValueError("formato_custodia")
    magic, ident, nb, nj = _CAB.unpack_from(dados)
    if (magic != _MAGIC or not 0 < nb <= _LIMITE or not 0 < nj <= _LIMITE
            or len(dados) != _CAB.size + nb + nj):
        raise ValueError("formato_custodia")
    origem = contexto["identidade_esperada"]
    if recibo.id_arquivo in (origem.diretorio, origem.trava, origem.diario, ident):
        raise ValueError("recibo_custodia")
    c = CapturaDiario(origem, ident, dados[_CAB.size:_CAB.size + nb], dados[_CAB.size + nb:])
    if vincular_captura(**contexto, captura=c).sha256_evidencia != recibo.sha256_evidencia:
        raise ValueError("digest_custodia")
    return c


def _guardar(cadeia, contexto):
    origem = contexto["identidade_esperada"]
    _cadeia_conferida(cadeia, origem)
    win, nome, sid, volume, _, _ = cadeia
    c = _capturar(cadeia, origem)
    digest = vincular_captura(**contexto, captura=c).sha256_evidencia
    dados = _CAB.pack(_MAGIC, c.id_journal, len(c.banco), len(c.journal)) + c.banco + c.journal
    arquivo = _nome(nome, digest)
    with win.abrir(arquivo, diretorio=False, criar=True, escrever=True) as h:
        _, ident = win.identidade(h, diretorio=False)
        recibo = ReciboCustodia(digest, ident)
        if (ident in (origem.diretorio, origem.trava, origem.diario, c.id_journal)
                or _conferir(win, h, arquivo, sid, volume) != ident):
            raise trava.ErroTravaAtualizacao("vinculo_custodia")
        win.escrever_novo(h, dados)
        lido = win.ler_limitado(h, _MAX)
        if (lido != dados or _conferir(win, h, arquivo, sid, volume) != ident
                or _decodificar(lido, contexto, recibo) != c):
            raise trava.ErroTravaAtualizacao("persistencia_custodia")
    return recibo


def custodiar(pasta, *, inscricao, identidade_esperada, escopo, caminho):
    """Captura e grava um novo pacote privado sob a trava da origem.

    Recibo deve ser conservado independentemente por autoridade confiavel.
    Nunca reutiliza arquivo existente, remove residuos ou autentica inscricao.
    """
    contexto = _contexto(inscricao, identidade_esperada, escopo, caminho)
    with trava._cadeia(pasta) as cadeia:
        return _guardar(cadeia, contexto)


def ler_custodia(pasta, *, inscricao, identidade_esperada, escopo, caminho, recibo):
    """Revalida pacote existente contra recibo externo; sem tocar no banco/journal."""
    contexto = _contexto(inscricao, identidade_esperada, escopo, caminho)
    if type(recibo) is not ReciboCustodia:
        raise ValueError("recibo_custodia")
    with trava._cadeia(pasta) as cadeia:
        _cadeia_conferida(cadeia, identidade_esperada)
        win, nome, sid, volume, _, _ = cadeia
        arquivo = _nome(nome, recibo.sha256_evidencia)
        with win.abrir(arquivo, diretorio=False) as h:
            if _conferir(win, h, arquivo, sid, volume) != recibo.id_arquivo:
                raise trava.ErroTravaAtualizacao("vinculo_custodia")
            dados = win.ler_limitado(h, _MAX)
            if _conferir(win, h, arquivo, sid, volume) != recibo.id_arquivo:
                raise trava.ErroTravaAtualizacao("vinculo_custodia")
            return _decodificar(dados, contexto, recibo)
