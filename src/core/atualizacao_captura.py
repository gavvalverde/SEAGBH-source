"""K70-U2C3B2C2: captura limitada e somente leitura, nunca recuperacao."""
from dataclasses import dataclass, field
from hashlib import sha256

from . import atualizacao_trava as trava
from .atualizacao_armazenamento import IdentidadeArmazenamento
from .atualizacao_diario import _NOME

_LIMITE = 16 * 1024 * 1024  # por arquivo; diagnostico experimental
_MAGIC = bytes.fromhex("d9d505f920a163d7")


def _potencia(n, minimo, maximo):
    return minimo <= n <= maximo and n & (n - 1) == 0


def _inspecionar(banco, journal):
    """Filtro superficial; nao demonstra journal quente, autentico ou seguro."""
    if (len(banco) < 100 or banco[:16] != b"SQLite format 3\x00"
            or banco[18:20] != b"\x01\x01"):
        raise trava.ErroTravaAtualizacao("cabecalho_banco")
    pagina = int.from_bytes(banco[16:18], "big")
    pagina = 65536 if pagina == 1 else pagina
    if not _potencia(pagina, 512, 65536) or len(banco) % pagina:
        raise trava.ErroTravaAtualizacao("cabecalho_banco")
    if len(journal) < 28 or journal[:8] != _MAGIC:
        raise trava.ErroTravaAtualizacao("cabecalho_journal")
    setor = int.from_bytes(journal[20:24], "big")
    pagina_j = int.from_bytes(journal[24:28], "big")
    if (not _potencia(setor, 512, 65536) or pagina_j != pagina
            or len(journal) < setor + pagina + 8 or journal.endswith(_MAGIC)):
        raise trava.ErroTravaAtualizacao("cabecalho_journal")


@dataclass(frozen=True, slots=True)
class CapturaDiario:
    identidade: IdentidadeArmazenamento
    id_journal: int
    banco: bytes = field(repr=False)
    journal: bytes = field(repr=False)

    @property
    def sha256_banco(self):
        return sha256(self.banco).hexdigest()

    @property
    def sha256_journal(self):
        return sha256(self.journal).hexdigest()


def _sem_wal(win, arquivo):
    for sufixo in ("-wal", "-shm"):
        if not win.ausente(arquivo + sufixo):
            raise trava.ErroTravaAtualizacao("auxiliar_existente")


def _conferir(win, h, nome, sid, volume):
    v, ident = win.identidade(h, diretorio=False, vazio=False)
    if v != volume or win.nome(h) != nome:
        raise trava.ErroTravaAtualizacao("identidade_captura")
    win.validar_acl(h, sid, diretorio=False)
    return ident


def _capturar(cadeia, esperado):
    win, nome, sid, volume, diretorio, id_trava = cadeia
    arquivo = nome + "\\" + _NOME
    residuo = arquivo + "-journal"
    _sem_wal(win, arquivo)
    # Ambos os handles exclusivos: negar compartilhamento read/write/delete.
    with win.abrir(arquivo, diretorio=False) as b, win.abrir(residuo, diretorio=False) as j:
        id_b = _conferir(win, b, arquivo, sid, volume)
        id_j = _conferir(win, j, residuo, sid, volume)
        observado = IdentidadeArmazenamento(nome, sid, volume, diretorio, id_trava, id_b)
        if observado != esperado or not 0 < id_j < 2**64 or id_j in (diretorio, id_trava, id_b):
            raise trava.ErroTravaAtualizacao("vinculo_armazenamento")
        banco = win.ler_limitado(b, _LIMITE)
        journal = win.ler_limitado(j, _LIMITE)
        if (_conferir(win, b, arquivo, sid, volume) != id_b
                or _conferir(win, j, residuo, sid, volume) != id_j):
            raise trava.ErroTravaAtualizacao("identidade_captura")
        _sem_wal(win, arquivo)
        _inspecionar(banco, journal)
        return CapturaDiario(observado, id_j, banco, journal)


def capturar(pasta, esperado):
    """Devolve bytes de diagnostico, nao uma prova de autenticidade.

    Somente objetos existentes e identidade previamente inscrita; sem SQLite,
    sem gravar destino, sem apagar journal. A cadeia/trava permanece retida
    durante a captura. Nao usar bytes capturados para recuperacao automatica.
    """
    if type(esperado) is not IdentidadeArmazenamento:
        raise trava.ErroTravaAtualizacao("vinculo_armazenamento")
    with trava._cadeia(pasta) as cadeia:
        return _capturar(cadeia, esperado)
