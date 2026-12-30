"""K70-U2C3B3: bootstrap experimental exclusivo, sem inscricao ou instalacao."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import os

from . import atualizacao_trava as trava
from .atualizacao_ancora import MarcoDiario
from .atualizacao_armazenamento import IdentidadeArmazenamento, _DiarioGUID, _sem_auxiliares
from .atualizacao_diario import LeituraDiario, _NOME
from .atualizacao_transacao import EstadoTransacao


@dataclass(frozen=True, slots=True)
class ProvisionamentoDiario:
    identidade: IdentidadeArmazenamento
    marco: MarcoDiario


@contextmanager
def _pais(caminho):
    win = trava._Windows()
    try:
        win._acl.validar_volume(caminho.anchor)
        sid = win._acl.operador()
    except OSError:
        raise trava.ErroTravaAtualizacao("volume_ou_identidade") from None
    with ExitStack() as pilha:
        raiz = pilha.enter_context(win.abrir(caminho.anchor, diretorio=True, estabilizar=True))
        volume, _ = win.identidade(raiz, diretorio=True)
        nome = trava._raiz_guid(win.nome(raiz))
        try:
            win._acl.validar_volume(nome)
        except OSError:
            raise trava.ErroTravaAtualizacao("volume_ou_identidade") from None
        win.validar_acl(raiz, sid, diretorio=True, ancestral=True)
        nome = trava._filhos(win, pilha, nome, volume, caminho.parts[1:-1], sid,
                            todos_ancestrais=True)
        yield win, pilha, nome, sid, volume


def _validar(win, h, nome, sid, volume, *, diretorio, vazio=True):
    v, ident = win.identidade(h, diretorio=diretorio, vazio=vazio)
    if v != volume or win.nome(h) != nome:
        raise trava.ErroTravaAtualizacao("identidade_provisionamento")
    win.validar_acl(h, sid, diretorio=diretorio)
    return ident


def _provisionar(win, pilha, pai, sid, volume, parte, estado):
    # Pai e todos os ancestrais validados e retidos; parte ja validada.
    nome = pai.rstrip("\\") + "\\" + parte
    win.criar_diretorio_exclusivo(nome, sid)
    h = pilha.enter_context(win.abrir(nome, diretorio=True, estabilizar=True))
    id_dir = _validar(win, h, nome, sid, volume, diretorio=True)
    lock = nome + "\\" + trava._NOME
    arquivo = nome + "\\" + _NOME
    l = pilha.enter_context(win.abrir(lock, diretorio=False, criar=True))
    id_lock = _validar(win, l, lock, sid, volume, diretorio=False)
    _sem_auxiliares(win, arquivo)
    b = pilha.enter_context(win.abrir(arquivo, diretorio=False, estabilizar=True, criar=True))
    id_banco = _validar(win, b, arquivo, sid, volume, diretorio=False)
    identidade = IdentidadeArmazenamento(nome, sid, volume, id_dir, id_lock, id_banco)

    def conferir(*, vazio=False):
        if (_validar(win, h, nome, sid, volume, diretorio=True) != id_dir
                or _validar(win, l, lock, sid, volume, diretorio=False) != id_lock
                or _validar(win, b, arquivo, sid, volume, diretorio=False, vazio=vazio) != id_banco):
            raise trava.ErroTravaAtualizacao("identidade_provisionamento")
        _sem_auxiliares(win, arquivo)

    conferir(vazio=True)
    diario = _DiarioGUID(nome, estado.piso.escopo, estado.caminho)
    leitura = diario._inicializar_criado(estado)
    conferir()
    if leitura != LeituraDiario(0, estado) or diario.ler() != leitura:
        raise trava.ErroTravaAtualizacao("bootstrap_divergente")
    conferir()
    marco = diario.marco()
    conferir()
    if (type(marco) is not MarcoDiario or marco.revisao != 0
            or marco.piso != estado.piso or marco.caminho != estado.caminho):
        raise trava.ErroTravaAtualizacao("bootstrap_divergente")
    return ProvisionamentoDiario(identidade, marco)


def provisionar(pasta, estado):
    """Cria somente um novo diretorio final e dois arquivos exclusivos.

    Estado inicial deve vir de autoridade confiavel; nao autentica, nao
    consulta ou inscreve ancora e nao autoriza instalacao. Qualquer falha
    conserva residuos; nunca reutiliza diretorio existente nem reinicializa.
    Somente NTFS local; assume SID autorizado/administradores confiaveis.
    """
    if type(estado) is not EstadoTransacao or estado.pendente is not None:
        raise trava.ErroTravaAtualizacao("bootstrap")
    if os.name != "nt":
        raise trava.ErroTravaAtualizacao("plataforma")
    caminho = trava._caminho(pasta)
    with _pais(caminho) as pais:
        return _provisionar(*pais, caminho.name, estado)
