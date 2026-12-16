"""Leitor limitado do CArchive onefile. Não importa, executa ou extrai membros."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import struct
import zlib

from .politica import (
    FONTES, MARCA, MAX_ARQUIVO, RECURSOS, Membro, Plano, Recusa, digest, exigir, ler, nome_seguro,
)

_COOKIE = struct.Struct("!8sIIII64s")
_ENTRADA = struct.Struct("!IIIIBc")
_MAGIC = b"MEI\014\013\012\013\016"
_MAX_MEMBRO = 64 * 1024 * 1024
_MAX_TOC = 4 * 1024 * 1024


@dataclass(frozen=True)
class Registro:
    commit: str
    versao: str
    variante: str
    manifesto_sha256: str
    executavel_sha256: str
    quantidade: int


def _pe(prefixo):
    """Perfil restrito a PE32+ AMD64 com CArchive no fim e sem certificado anexado."""
    exigir(len(prefixo) >= 64 and prefixo[:2] == b"MZ", "pe_invalido")
    pe, = struct.unpack_from("<I", prefixo, 60)
    exigir(64 <= pe <= len(prefixo) - 24 and prefixo[pe:pe+4] == b"PE\0\0", "pe_invalido")
    maquina, secoes, _, _, _, tamanho, _ = struct.unpack_from("<HHIIIHH", prefixo, pe+4)
    opt = pe + 24
    tabela = opt + tamanho
    exigir(maquina == 0x8664 and 1 <= secoes <= 96 and tamanho >= 152
           and tabela + 40 * secoes <= len(prefixo), "pe_cabecalho")
    exigir(struct.unpack_from("<H", prefixo, opt)[0] == 0x20B
           and struct.unpack_from("<I", prefixo, opt+108)[0] >= 5
           and prefixo[opt+144:opt+152] == bytes(8), "pe_perfil")
    for i in range(secoes):
        tam, inicio = struct.unpack_from("<II", prefixo, tabela + i * 40 + 16)
        exigir(not tam or tabela + 40 * secoes <= inicio <= len(prefixo) - tam, "pe_secao")


def _conteudo(bruto, comprimido, tamanho):
    if comprimido:
        leitor = zlib.decompressobj()
        dados = leitor.decompress(bruto, tamanho + 1)
        exigir(leitor.eof and not leitor.unused_data and not leitor.unconsumed_tail,
               "compressao_invalida")
    else:
        dados = bruto
    exigir(len(dados) == tamanho, "tamanho_divergente")
    return dados


def _indice(exe: bytes, plano: Plano) -> tuple[Membro, ...]:
    exigir(_COOKIE.size < len(exe) <= MAX_ARQUIVO, "tamanho_executavel")
    magic, total, pos, tam, python, dll = _COOKIE.unpack_from(exe, len(exe) - _COOKIE.size)
    exigir(magic == _MAGIC and python == 312 and dll == b"python312.dll".ljust(64, b"\0"),
           "cookie_invalido")
    exigir(0 < tam <= _MAX_TOC and pos + tam + _COOKIE.size == total < len(exe),
           "limites_indice")
    inicio = len(exe) - total
    prefixo = memoryview(exe)[:inicio]
    _pe(prefixo)
    exigir(digest(prefixo) == plano.bootloader, "bootloader_divergente")
    toc = memoryview(exe)[inicio + pos:inicio + pos + tam]
    membros = []
    vistos = set()
    diretorios = set()
    cursor = offset = expandido = 0
    while cursor < tam:
        exigir(len(membros) < 8192 and tam - cursor >= _ENTRADA.size, "indice_invalido")
        passo, local, usado, tamanho, flag, tipo = _ENTRADA.unpack_from(toc, cursor)
        exigir(_ENTRADA.size < passo <= min(tam - cursor, 2112) and passo % 16 == 0,
               "passo_invalido")
        campo = bytes(toc[cursor + _ENTRADA.size:cursor + passo])
        nome, nul, resto = campo.partition(b"\0")
        exigir(nul and len(resto) < 16 and not any(resto), "terminador_invalido")
        destino = nome_seguro(nome.decode("utf-8"))
        chave = destino.casefold()
        pais = {chave[:i] for i, c in enumerate(chave) if c == "/"}
        exigir(chave not in vistos and chave not in diretorios and not pais & vistos,
               "colisao_nome")
        vistos.add(chave)
        diretorios.update(pais)
        exigir(tipo in (b"x", b"b", b"s", b"m", b"M", b"z", b"o") and flag in (0, 1),
               "tipo_invalido")
        exigir(tipo != b"o" or (usado == tamanho == flag == 0), "opcao_invalida")
        expandido += tamanho
        exigir(local == offset and local + usado <= pos and tamanho <= _MAX_MEMBRO
               and expandido <= 2 * MAX_ARQUIVO, "limites_membro")
        bruto = memoryview(exe)[inicio + local:inicio + local + usado]
        dados = _conteudo(bruto, flag, tamanho)
        membro = Membro(destino, tipo.decode("ascii"), tamanho, digest(dados))
        exigir(len(membros) < len(plano.membros) and membro == plano.membros[len(membros)],
               "membro_nao_aprovado")
        membros.append(membro)
        cursor += passo
        offset += usado
    exigir(offset == pos and tuple(membros) == plano.membros, "manifesto_incompleto")
    return tuple(membros)


def validar_plano(plano: Plano):
    plano.identidade.validar()
    exigir(set(plano.insumos) == set(FONTES + RECURSOS), "inventario_divergente")
    exigir(all(re.fullmatch("[0-9a-f]{64}", h) for h in plano.insumos.values()),
           "digest_invalido")
    por_nome = {m.nome: m for m in plano.membros}
    exigir(len(por_nome) == len(plano.membros), "manifesto_duplicado")
    for m in plano.membros:
        exigir(nome_seguro(m.nome) == m.nome and re.fullmatch("[0-9a-f]{64}", m.sha256)
               and 0 <= m.tamanho <= _MAX_MEMBRO, "membro_invalido")
    for nome in RECURSOS:
        item = por_nome.get(nome)
        exigir(item and item.tipo == "x" and item.sha256 == plano.insumos[nome],
               "recurso_divergente")
    marca = plano.marca()
    exigir(por_nome.get(MARCA) == Membro(MARCA, "x", len(marca), digest(marca)),
           "origem_divergente")
    for nome, tipo in (("main_qt", "s"), ("python312.dll", "b"), ("PYZ.pyz", "z")):
        exigir(nome in por_nome and por_nome[nome].tipo == tipo, "runtime_ausente")


def inspecionar(caminho: Path, plano: Plano) -> Registro:
    try:
        validar_plano(plano)
        dados = ler(caminho)
        membros = _indice(dados, plano)
        origem = plano.identidade
        return Registro(origem.commit, origem.versao, origem.variante,
                        plano.manifesto_sha256(), digest(dados), len(membros))
    except (OSError, UnicodeError, struct.error, zlib.error, OverflowError):
        raise Recusa("inspecao_indisponivel") from None
