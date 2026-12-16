"""Fronteiras de construção e publicação. Nenhum acesso a rede ou execução do produto."""
from __future__ import annotations

import ast
from dataclasses import asdict
import os
import shutil
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp

from . import politica
from .arquivo import Registro, inspecionar, validar_plano
from .windows import proteger_origens
from .politica import (
    FONTES, MARCA, RECURSOS, Plano, Recusa, canonico, conferir_tipo, digest,
    exigir, ler, nome_seguro,
)


def _versao(fonte: bytes) -> str:
    try:
        arvore = ast.parse(fonte)
        valores = [n.value.value for n in arvore.body if isinstance(n, ast.Assign)
                   and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                   and n.targets[0].id == "__version__" and isinstance(n.value, ast.Constant)]
    except (SyntaxError, ValueError):
        raise Recusa("fonte_versao_invalida") from None
    exigir(len(valores) == 1 and isinstance(valores[0], str), "versao_ambigua")
    return valores[0]


def _inventario(pasta: Path, nomes: set[str]):
    """Não segue links. Rejeita até diretórios vazios que não pertencem ao plano."""
    conferir_tipo(pasta, pasta=True)
    esperados = {nome.split("/", 1)[0] for nome in nomes}
    exigir({p.name for p in pasta.iterdir()} == esperados, "arvore_divergente")
    for parte in esperados:
        filhos = {n.split("/", 1)[1] for n in nomes if n.startswith(parte + "/")}
        if filhos:
            _inventario(pasta / parte, filhos)
        else:
            conferir_tipo(pasta / parte)


def conferir_arvore(pasta: Path, plano: Plano):
    _inventario(pasta, set(FONTES + RECURSOS + (MARCA,)))
    for nome in FONTES + RECURSOS:
        exigir(digest(ler(pasta / nome)) == plano.insumos[nome], "insumo_divergente")
    exigir(ler(pasta / MARCA) == plano.marca(), "origem_divergente")


def preparar(raiz: Path, pasta: Path, plano: Plano, commit: str):
    validar_plano(plano)
    exigir(commit == plano.identidade.commit, "commit_divergente")
    conferir_tipo(pasta.parent, pasta=True)
    pasta.mkdir(mode=0o700)
    for nome in FONTES + RECURSOS:
        dados = ler(raiz / "src" / nome)
        exigir(digest(dados) == plano.insumos[nome], "insumo_divergente")
        if nome == "core/versao.py":
            exigir(_versao(dados) == plano.identidade.versao, "versao_divergente")
        alvo = pasta / nome
        alvo.parent.mkdir(exist_ok=True, mode=0o700)
        conferir_tipo(alvo.parent, pasta=True)
        with alvo.open("xb") as saida:
            saida.write(dados)
    with (pasta / MARCA).open("xb") as saida:
        saida.write(plano.marca())
    conferir_arvore(pasta, plano)


def conferir_analise(analise, plano: Plano, *, proteger=None):
    """Exige cada entrada da Analysis, inclusive módulos e arquivos de hooks."""
    vistos = set()
    for grupo in ("scripts", "pure", "binaries", "datas"):
        for nome, origem, tipo in getattr(analise, grupo):
            chave = (grupo, nome_seguro(nome))
            exigir(chave not in vistos and chave in plano.analise, "hook_nao_aprovado")
            esperado, sha = plano.analise[chave]
            exigir(tipo == esperado and tipo in {
                "DATA", "BINARY", "EXTENSION", "PYMODULE", "PYSOURCE",
            } and origem, "origem_hook_divergente")
            caminho = Path(origem)
            if proteger is not None:
                proteger(caminho)
            exigir(digest(ler(caminho)) == sha, "origem_hook_divergente")
            vistos.add(chave)
    exigir(vistos == set(plano.analise), "analise_incompleta")


def _gravar(caminho: Path, dados: bytes):
    with caminho.open("xb") as arquivo:
        exigir(arquivo.write(dados) == len(dados), "escrita_incompleta")
        arquivo.flush()
        os.fsync(arquivo.fileno())


def _montar_lote(artefato: Path, lote: Path, plano: Plano) -> Registro:
    registro = inspecionar(artefato, plano)
    dados = ler(artefato)
    exigir(digest(dados) == registro.executavel_sha256, "executavel_alterado")
    copia = lote / "SEAGBH.exe"
    _gravar(copia, dados)
    exigir(digest(ler(copia)) == registro.executavel_sha256, "copia_divergente")
    _gravar(lote / "inspecao-seg01a.json", canonico(asdict(registro)))
    return registro


def construir(raiz: Path, analysis, pyz, exe, conf: dict) -> Registro:
    """Publica o par EXE/recibo em uma única mudança de nome de diretório."""
    plano = politica.PLANO_BUILD
    exigir(plano is not None, "build_sem_plano_aprovado")
    exigir(sys.platform == "win32" and (3, 12, 4) <= sys.version_info[:3] < (3, 13)
           and sys.prefix != sys.base_prefix and sys.maxsize > 2**32, "ambiente_invalido")
    commit = subprocess.check_output(
        ["git", "-C", str(raiz), "rev-parse", "--verify", "HEAD"],
        text=True, timeout=10, stderr=subprocess.DEVNULL,
    ).strip()
    destino = Path(conf["distpath"])
    conferir_tipo(destino, pasta=True)
    exigir(not any(destino.iterdir()), "destino_nao_vazio")
    # CPython 3.12.4+ aplica DACL restrita ao mkdir 0700 de mkdtemp.
    lote = Path(mkdtemp(dir=destino.parent, prefix=".seg01a-lote-"))
    try:
        with TemporaryDirectory(dir=destino.parent, prefix=".seg01a-build-") as tmp:
            area = Path(tmp)
            pasta = area / "src"
            preparar(raiz, pasta, plano, commit)
            datas = [(str(pasta / n), str(Path(n).parent)) for n in (*RECURSOS, MARCA)]
            with proteger_origens(area) as proteger:
                for nome in (*FONTES, *RECURSOS, MARCA):
                    proteger(pasta / nome)
                conferir_arvore(pasta, plano)
                a = analysis([str(pasta / "main_qt.py")], pathex=[str(pasta)],
                             datas=datas, binaries=[], hookspath=[], runtime_hooks=[], optimize=0)
                conferir_arvore(pasta, plano)
                conferir_analise(a, plano, proteger=proteger)
                anterior = conf["distpath"]
                try:
                    conf["distpath"] = str(area)
                    exe(pyz(a.pure), a.scripts, a.binaries, a.datas, [],
                        name="SEAGBH", icon=[str(pasta / RECURSOS[0])], upx=False, console=False)
                finally:
                    conf["distpath"] = anterior
                conferir_arvore(pasta, plano)
            registro = _montar_lote(area / "SEAGBH.exe", lote, plano)

        # A limpeza do build já terminou. O Windows recusa substituir um destino existente.
        conferir_tipo(destino, pasta=True)
        exigir(not any(destino.iterdir()), "destino_nao_vazio")
        lote.rename(destino / "equipalvo-validado")
    except BaseException:
        try:
            shutil.rmtree(lote)
        except OSError as erro:
            raise Recusa("limpeza_lote_pendente") from erro
        raise
    return registro


def conferir_publicacao(caminho: Path, versao: str, url: str, sha: str) -> Registro:
    """A aprovação vinculada à URL e aos bytes deve vir de revisão posterior."""
    ref = politica.LIBERACAO
    exigir(ref is not None, "publicacao_sem_liberacao")
    exigir(versao == ref.plano.identidade.versao and url == ref.url and url.startswith("https://")
           and sha == ref.executavel_sha256, "publicacao_divergente")
    exigir(ref.plano.manifesto_sha256() == ref.manifesto_sha256, "plano_divergente")
    registro = inspecionar(caminho, ref.plano)
    exigir(registro.executavel_sha256 == ref.executavel_sha256, "executavel_divergente")
    return registro
