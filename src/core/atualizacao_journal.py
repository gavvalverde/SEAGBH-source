"""K70-U2C3B2C3: perfil estrutural restrito; nunca recupera ou autoriza."""
from dataclasses import dataclass
from hashlib import sha256
from struct import unpack_from

_LIMITE = 16 * 1024 * 1024
_MAGIC = bytes.fromhex("d9d505f920a163d7")


class ErroJournal(ValueError):
    """Envelope fora do perfil admitido; nao implica corrupcao definitiva."""


@dataclass(frozen=True, slots=True)
class EstruturaJournal:
    pagina: int
    setor: int
    paginas_originais: int
    segmentos: int
    registros: int
    sha256_banco: str
    sha256_journal: str


def _potencia(n):
    return 512 <= n <= 65536 and n & (n - 1) == 0


def _checksum(dados, nonce):
    # Mesmo algoritmo de pager_cksum: amostragem, nao hash criptografico.
    return (nonce + sum(dados[i] for i in range(len(dados) - 200, 0, -200))) & 0xFFFFFFFF


def analisar(banco, journal):
    """Valida todos os bytes do envelope finito suportado, sem E/S.

    Somente rollback journal com contagens positivas explicitas, setores
    consistentes, padding zero e EOF exato. Nao aceita caudas nao validadas,
    super-journal ou contagem inferida. Nao valida B-tree, proveniencia,
    estado quente, frescor ou semantica; checksum SQLite e parcial.
    """
    if (type(banco) is not bytes or type(journal) is not bytes
            or not 0 < len(banco) <= _LIMITE or not 0 < len(journal) <= _LIMITE):
        raise ErroJournal("entrada")
    if len(banco) < 100 or banco[:16] != b"SQLite format 3\x00" or banco[18:20] != b"\x01\x01":
        raise ErroJournal("banco")
    pagina = int.from_bytes(banco[16:18], "big")
    pagina = 65536 if pagina == 1 else pagina
    if not _potencia(pagina) or len(banco) % pagina:
        raise ErroJournal("banco")
    if journal.endswith(_MAGIC):
        raise ErroJournal("trailer")
    pos = segmentos = 0
    setor = originais = None
    vistas = set()
    while pos < len(journal):
        if len(journal) - pos < 28 or journal[pos:pos + 8] != _MAGIC:
            raise ErroJournal("cauda" if segmentos else "cabecalho")
        n, nonce, orig, sec, pg = unpack_from(">5I", journal, pos + 8)
        if (not _potencia(sec) or pg != pagina or not 0 < orig <= _LIMITE // pagina
                or not 0 < n < 0xFFFFFFFF or n > orig - len(vistas)):
            raise ErroJournal("cabecalho")
        if segmentos and (sec != setor or orig != originais):
            raise ErroJournal("cabecalho")
        setor, originais = sec, orig
        inicio = pos + setor
        fim = inicio + n * (pagina + 8)
        if fim > len(journal):
            raise ErroJournal("truncado")
        if any(journal[pos + 28:inicio]):
            raise ErroJournal("padding")
        for offset in range(inicio, fim, pagina + 8):
            numero = unpack_from(">I", journal, offset)[0]
            if not 0 < numero <= originais or numero in vistas:
                raise ErroJournal("pagina")
            dados = journal[offset + 4:offset + 4 + pagina]
            if _checksum(dados, nonce) != unpack_from(">I", journal, offset + 4 + pagina)[0]:
                raise ErroJournal("checksum")
            vistas.add(numero)
        segmentos += 1
        if fim == len(journal):
            break
        pos = (fim + setor - 1) // setor * setor
        if pos >= len(journal):
            raise ErroJournal("cauda")
        if any(journal[fim:pos]):
            raise ErroJournal("padding")
    return EstruturaJournal(pagina, setor, originais, segmentos, len(vistas),
                            sha256(banco).hexdigest(), sha256(journal).hexdigest())
