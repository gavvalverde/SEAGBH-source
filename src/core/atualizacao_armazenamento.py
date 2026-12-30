"""K70-U2C3B2B: ensaio de diario existente protegido, sem bootstrap ou instalacao."""
from contextlib import contextmanager
from dataclasses import dataclass
import re
from threading import get_ident
from urllib.parse import quote

from . import atualizacao_trava as trava
from .atualizacao_diario import DiarioAtualizacao, _NOME
from .atualizacao_autenticidade import _inteiro


@dataclass(frozen=True, slots=True)
class IdentidadeArmazenamento:
    nome: str
    sid: str
    volume: int
    diretorio: int
    trava: int
    diario: int

    def __post_init__(self):
        if (type(self.nome) is not str or type(self.sid) is not str
                or not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+)+", self.sid)
                or not _inteiro(self.volume, 0, 2**32 - 1)
                or not all(_inteiro(i, 1, 2**64 - 1)
                           for i in (self.diretorio, self.trava, self.diario))
                or len({self.diretorio, self.trava, self.diario}) != 3):
            raise trava.ErroTravaAtualizacao("identidade_armazenamento")
        raiz, separador, resto = self.nome.partition("}\\")
        if not separador or not resto:
            raise trava.ErroTravaAtualizacao("identidade_armazenamento")
        trava._raiz_guid(raiz + separador)
        # Reutilizar a validacao de segmentos, sem aceitar caminhos arbitrarios.
        trava._caminho("C:\\" + resto)


def _sem_auxiliares(win, arquivo):
    for sufixo in ("-journal", "-wal", "-shm"):
        if not win.ausente(arquivo + sufixo):
            raise trava.ErroTravaAtualizacao("auxiliar_existente")


@contextmanager
def _objetos(win, nome, sid, volume, diretorio, id_trava):
    arquivo = nome + "\\" + _NOME
    _sem_auxiliares(win, arquivo)
    # Leitura compartilhada com SQLite, escrita permitida, sem share-delete.
    with win.abrir(arquivo, diretorio=False, estabilizar=True) as h:
        v, id_diario = win.identidade(h, diretorio=False, vazio=False)
        if v != volume:
            raise trava.ErroTravaAtualizacao("volume")
        identidade = IdentidadeArmazenamento(nome, sid, volume, diretorio, id_trava, id_diario)

        def conferir():
            if (win.identidade(h, diretorio=False, vazio=False) != (volume, id_diario)
                    or win.nome(h) != arquivo):
                raise trava.ErroTravaAtualizacao("identidade_diario")
            win.validar_acl(h, sid, diretorio=False)
            _sem_auxiliares(win, arquivo)

        conferir()
        yield identidade, conferir


class _DiarioGUID(DiarioAtualizacao):
    def _uri(self):
        # Path.as_uri() interpretaria o namespace GUID como autoridade UNC.
        # Codificar inclusive as barras e '?' para que SQLite receba o nome literal.
        return "file:" + quote(str(self._arquivo), safe="") + "?mode=rw"


class _SessaoDiario:
    def __init__(self, diario, conferir):
        self._diario, self._conferir = diario, conferir
        self._thread = get_ident()
        self._ativo = True

    def _executar(self, funcao, *args, **kwargs):
        if not self._ativo or get_ident() != self._thread:
            raise trava.ErroTravaAtualizacao("sessao")
        # Falha invalida esta sessao. Nao repetir commit por suposicao.
        self._ativo = False
        self._conferir()
        resultado = funcao(*args, **kwargs)
        self._conferir()
        self._ativo = True
        return resultado

    def ler(self):
        return self._executar(self._diario.ler)

    def marco(self):
        return self._executar(self._diario.marco)

    def preparar(self, esperado, candidato):
        return self._executar(self._diario.preparar, esperado, candidato)

    def encerrar(self, esperado, registro, observacao, *, confirmar_candidato):
        return self._executar(self._diario.encerrar, esperado, registro, observacao,
                              confirmar_candidato=confirmar_candidato)


@contextmanager
def _sessao_objetos(cadeia, esperado, escopo, caminho):
    with _objetos(*cadeia) as (observado, conferir):
        if type(esperado) is not IdentidadeArmazenamento or observado != esperado:
            raise trava.ErroTravaAtualizacao("vinculo_armazenamento")
        sessao = _SessaoDiario(_DiarioGUID(observado.nome, escopo, caminho), conferir)
        try:
            yield sessao
        finally:
            sessao._ativo = False


def observar_identidade(pasta):
    """Inspecao para inscricao externa explicita; nunca autoaprova ou inicializa."""
    with trava._cadeia(pasta) as cadeia, _objetos(*cadeia) as (observado, _):
        return observado


@contextmanager
def abrir_diario(pasta, esperado, escopo, caminho):
    """Diario existente sob cadeia e trava; identidade esperada vem de autoridade.

    Nenhum bootstrap, reparo de journal ou integracao operacional. Um journal
    residual exige intervencao, inclusive apos crash. A API assume SID e
    administradores confiaveis e nao prova autenticidade ou frescor da ancora.
    """
    if type(esperado) is not IdentidadeArmazenamento:
        raise trava.ErroTravaAtualizacao("vinculo_armazenamento")
    with trava._cadeia(pasta) as cadeia, _sessao_objetos(cadeia, esperado, escopo, caminho) as sessao:
        yield sessao
