"""SEG-01A. CArchive sintético, sem bootloader funcional, rede ou aplicativo."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

from tools.distribuicao import fluxo, politica
from tools.distribuicao.windows import proteger_origens
from tools.distribuicao.arquivo import inspecionar
from tools.distribuicao.politica import (
    FONTES, MARCA, RECURSOS, VARIANTE, Identidade, Liberacao, Membro, Plano,
    Recusa, digest,
)


def cabecalho():
    # PE32+ AMD64 com uma seção inerte. Nenhum código de máquina.
    dados = bytearray(1024)
    dados[:2] = b"MZ"
    struct.pack_into("<I", dados, 60, 128)
    struct.pack_into("<4sHHIIIHH", dados, 128, b"PE\0\0", 0x8664, 1, 0, 0, 0, 240, 34)
    struct.pack_into("<H", dados, 152, 0x20B)
    struct.pack_into("<I", dados, 152 + 108, 16)
    struct.pack_into("<II", dados, 392 + 16, 512, 512)
    return bytes(dados)


def empacotar(entradas):
    # Layout do CArchiveWriter. A fixture não importa o leitor ou suas constantes.
    dados = bytearray()
    indice = bytearray()
    for nome, tipo, conteudo, flag in entradas:
        bruto = zlib.compress(conteudo) if flag else conteudo
        campo = nome.encode("utf-8") + b"\0"
        passo = (18 + len(campo) + 15) // 16 * 16
        indice += struct.pack("!IIIIBc", passo, len(dados), len(bruto), len(conteudo),
                              flag, tipo.encode("ascii"))
        indice += campo.ljust(passo - 18, b"\0")
        dados += bruto
    cookie = struct.pack("!8sIIII64s", b"MEI\x0c\x0b\x0a\x0b\x0e",
                         len(dados) + len(indice) + 88, len(dados), len(indice),
                         312, b"python312.dll")
    return cabecalho() + dados + indice + cookie


class BarreiraDistribuicao(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.exe = self.raiz / "inerte.bin"
        self.pasta = self.raiz / "entrada"
        self.id = Identidade("a" * 40, "9.1.2", VARIANTE)
        self.fontes = {n: n.encode() for n in FONTES + RECURSOS}
        self.fontes["core/versao.py"] = b'__version__ = "9.1.2"\n'
        for nome, dados in self.fontes.items():
            p = self.raiz / "src" / nome
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(dados)
        plano = Plano(self.id, {n: digest(b) for n, b in self.fontes.items()},
                      {}, (), digest(cabecalho()))
        self.entradas = [
            ("main_qt", "s", b"fixture", 1), ("python312.dll", "b", b"runtime", 1),
            ("PYZ.pyz", "z", b"opaque", 0), (MARCA, "x", plano.marca(), 1),
            *((n.replace("/", "\\"), "x", self.fontes[n], 1) for n in RECURSOS),
        ]
        self.plano = replace(plano, membros=self.membros(self.entradas))
        self.original = empacotar(self.entradas)
        self.exe.write_bytes(self.original)
        self.ref = Liberacao(self.plano, self.plano.manifesto_sha256(),
                             sha256(self.original).hexdigest(), "https://example.invalid/fixture")

    @staticmethod
    def membros(itens):
        return tuple(Membro(n.replace("\\", "/"), t, len(b), digest(b)) for n, t, b, _ in itens)

    def preparar(self):
        fluxo.preparar(self.raiz, self.pasta, self.plano, self.id.commit)

    def test_aceita_formato_real_com_dados_inertes_e_referencia_externa(self):
        registro = inspecionar(self.exe, self.plano)
        self.assertEqual(registro.quantidade, len(self.entradas))
        self.assertEqual(registro.executavel_sha256, self.ref.executavel_sha256)
        self.assertEqual(registro.manifesto_sha256, self.ref.manifesto_sha256)
        self.assertEqual((registro.commit, registro.versao, registro.variante),
                         (self.id.commit, self.id.versao, self.id.variante))
        with patch.object(politica, "LIBERACAO", self.ref):
            self.assertEqual(self.publicar(), registro)

    def test_categorias_aninhadas_mesmo_com_entrada_no_plano(self):
        for nome in ("Dados/cliente.db", "a/BASE.SQLITE3", "a/b.db-wal", "a/b.db-shm",
                     "a/Backups/item", "nested/arquivo.zip", "a/Relatórios/interno",
                     "relatorio.pdf", "tools/historico_excluidos.json", "historico_chaves.json",
                     "ui/.env.local", "a/.licenca.dat", "private/key.pem", "a/credentials.json",
                     "a/.vscode/settings.json", "copia.bak"):
            with self.subTest(nome=nome):
                itens = self.entradas + [(nome, "x", b"TESTE", 0)]
                self.exe.write_bytes(empacotar(itens))
                with self.assertRaisesRegex(Recusa, "categoria_privada|arquivo_composto"):
                    inspecionar(self.exe, replace(self.plano, membros=self.membros(itens)))

    def test_tipo_benigno_e_nome_neutro_nao_autorizam_um_extra(self):
        self.exe.write_bytes(empacotar(self.entradas + [("tema.qss", "x", b"extra", 1)]))
        with self.assertRaisesRegex(Recusa, "^membro_nao_aprovado$"):
            inspecionar(self.exe, self.plano)

    def test_proibe_omissao_alteracao_e_troca_de_tipo(self):
        for itens in (self.entradas[:-1], self.entradas[::-1],
                      [("main_qt", "m", b"fixture", 1)] + self.entradas[1:],
                      [("main_qt", "s", b"changed", 1)] + self.entradas[1:]):
            with self.subTest():
                self.exe.write_bytes(empacotar(itens))
                with self.assertRaises(Recusa):
                    inspecionar(self.exe, self.plano)

    def test_caminhos_ambiguos_ou_perigosos(self):
        for nome in (r"\\servidor\rede", r"C:\x", r"\raiz", "X:relativo", "/raiz", "../x",
                     "a//b", "a/./b", r"a\b/c", "a/b.", "a/b ", "a/b:stream", "NUL.txt",
                     "CONIN$", "a/COM¹.txt", "a/LpT2", "a/\u202etxt", "a/Ａ", "a/e\u0301",
                     "a/\x00resto", "a/te~1", "a/.. /b", "x/\t", "x/\u2215a"):
            with self.subTest(nome=nome):
                self.exe.write_bytes(empacotar(self.entradas + [(nome, "x", b"X", 0)]))
                with self.assertRaises(Recusa):
                    inspecionar(self.exe, self.plano)
        self.assertEqual(politica.nome_seguro("ação\\título.ico"), "ação/título.ico")

    def test_colisoes_windows_e_arquivo_como_diretorio(self):
        for nome in ("UI/STYLES_DARK.QSS", "main_qt", "ui", "PYZ.pyz/arquivo"):
            with self.subTest(nome=nome):
                self.exe.write_bytes(empacotar(self.entradas + [(nome, "x", b"x", 1)]))
                with self.assertRaisesRegex(Recusa, "colisao_nome"):
                    inspecionar(self.exe, self.plano)

    def test_rejeita_links_e_tipos_desconhecidos_no_indice(self):
        for tipo in ("n", "d", "?"):
            with self.subTest(tipo=tipo):
                self.exe.write_bytes(empacotar([("item", tipo, b"x", 0)] + self.entradas))
                with self.assertRaisesRegex(Recusa, "tipo_invalido"):
                    inspecionar(self.exe, self.plano)

    def test_limites_truncamento_e_cookie_falso(self):
        for dados in (b"", b"MZ", self.original[:-1], self.original + b"\x00",
                      self.original[:-90] + self.original[-88:], self.original[-88:],
                      b"XX" + self.original[2:]):
            self.exe.write_bytes(dados)
            with self.assertRaises(Recusa):
                inspecionar(self.exe, self.plano)

    def test_corrupcao_estrutural_sem_extracao(self):
        toc = len(self.original) - 88 - struct.unpack_from("!I", self.original, -72)[0]
        for pos, valor in (
            (-88, b"BAD"), (-80, b"\xff"*4), (-76, bytes(4)), (-72, bytes(4)),
            (-68, bytes(4)), (-64, b"x"), (toc, bytes(4)), (toc, b"\xff"*4),
            (toc+3, b"\x1f"), (toc+4, b"\x01"), (toc+8, b"\xff"*4),
            (toc+12, b"\xff"*4), (toc+16, b"\x02"), (toc+18, b"\xff"),
            (toc+18, b"a"*14), (toc+31, b"x"), (1024, b"\x00"), (800, b"x"),
        ):
            with self.subTest(pos=pos):
                dados = bytearray(self.original)
                struct.pack_into(f"{len(valor)}s", dados, pos, valor)
                self.exe.write_bytes(dados)
                with self.assertRaises(Recusa):
                    inspecionar(self.exe, self.plano)

    def test_tamanho_expandido_incorreto_e_fluxo_com_cauda(self):
        toc = len(self.original) - 88 - struct.unpack_from("!I", self.original, -72)[0]
        for campo, delta in ((12, -1), (12, 1), (8, 1), (8, -1)):
            dados = bytearray(self.original)
            valor, = struct.unpack_from("!I", dados, toc+campo)
            struct.pack_into("!I", dados, toc+campo, valor+delta)
            self.exe.write_bytes(dados)
            with self.assertRaises(Recusa):
                inspecionar(self.exe, self.plano)

    def test_marca_nao_prova_identidade(self):
        for identidade in (replace(self.id, commit="b"*40), replace(self.id, versao="8.0.0"),
                           replace(self.id, variante="administrador")):
            with self.subTest(identidade=identidade):
                with self.assertRaises(Recusa):
                    inspecionar(self.exe, replace(self.plano, identidade=identidade))
        itens = self.entradas.copy()
        itens[3] = (MARCA, "x", b"{}", 1)
        self.exe.write_bytes(empacotar(itens))
        with self.assertRaisesRegex(Recusa, "origem_divergente"):
            inspecionar(self.exe, replace(self.plano, membros=self.membros(itens)))

    def test_preparacao_nao_varre_dados_locais(self):
        # O spec legado incluía estas origens pelo diretório inteiro.
        for nome in ("seaghb.db", "Backups/item", "Relatórios/item", "privado.txt"):
            arquivo = self.raiz / "src" / nome
            arquivo.parent.mkdir(exist_ok=True)
            arquivo.write_bytes(b"nao distribuir")
        self.preparar()
        self.assertEqual({p.relative_to(self.pasta).as_posix() for p in self.pasta.rglob("*")
                          if p.is_file()}, set(FONTES + RECURSOS + (MARCA,)))
        (self.pasta / "extra").mkdir()
        with self.assertRaisesRegex(Recusa, "arvore_divergente"):
            fluxo.conferir_arvore(self.pasta, self.plano)

    def test_pre_build_recusa_commit_versao_e_insumo_divergentes(self):
        with self.assertRaisesRegex(Recusa, "commit_divergente"):
            fluxo.preparar(self.raiz, self.pasta, self.plano, "c"*40)
        (self.raiz / "src" / RECURSOS[0]).write_bytes(b"outro")
        with self.assertRaisesRegex(Recusa, "insumo_divergente"):
            self.preparar()
        (self.raiz / "src" / RECURSOS[0]).write_bytes(self.fontes[RECURSOS[0]])
        outro = replace(self.plano, identidade=replace(self.id, versao="7.0.0"))
        itens = self.entradas.copy()
        itens[3] = (MARCA, "x", outro.marca(), 1)
        with self.assertRaisesRegex(Recusa, "versao_divergente"):
            fluxo.preparar(self.raiz, self.raiz / "outra", replace(
                outro, membros=self.membros(itens)), self.id.commit)

    def test_hardlink_e_reparse_point(self):
        os.link(self.exe, self.raiz / "outro")
        with self.assertRaisesRegex(Recusa, "arquivo_invalido"):
            inspecionar(self.exe, self.plano)
        anterior = Path.lstat

        def lstat(p):
            if p == self.raiz:
                return SimpleNamespace(st_file_attributes=0x400)
            return anterior(p)

        with patch.object(Path, "lstat", lstat), self.assertRaisesRegex(Recusa, "link"):
            self.preparar()

    def test_link_real_ou_juncao_em_ancestral(self):
        alias = self.raiz / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.raiz / "src"), str(alias))
        else:
            alias.symlink_to(self.raiz / "src", target_is_directory=True)
        with self.assertRaisesRegex(Recusa, "link"):
            politica.ler(alias / "main_qt.py")

    def test_hooks_inclusive_pure_scripts_e_binaries(self):
        for grupo, tipo in (("datas", "DATA"), ("scripts", "PYSOURCE"),
                            ("pure", "PYMODULE"), ("binaries", "BINARY")):
            with self.subTest(grupo=grupo):
                a = SimpleNamespace(datas=[], scripts=[], pure=[], binaries=[])
                item = ("extra", str(self.exe), tipo)
                setattr(a, grupo, [item])
                with self.assertRaisesRegex(Recusa, "hook_nao_aprovado"):
                    fluxo.conferir_analise(a, self.plano)
                plano = replace(self.plano, analise={(grupo, "extra"): (tipo, digest(self.original))})
                fluxo.conferir_analise(a, plano)
                setattr(a, grupo, [])
                with self.assertRaisesRegex(Recusa, "analise_incompleta"):
                    fluxo.conferir_analise(a, plano)

    def publicar(self):
        return fluxo.conferir_publicacao(self.exe, self.id.versao, self.ref.url,
                                         self.ref.executavel_sha256)

    def test_sem_aprovacao_nem_build_nem_publicacao(self):
        construir = Mock()
        with self.assertRaisesRegex(Recusa, "build_sem_plano_aprovado"):
            fluxo.construir(self.raiz, construir, construir, construir, {})
        construir.assert_not_called()
        with self.assertRaisesRegex(Recusa, "publicacao_sem_liberacao"):
            self.publicar()

    def test_erro_de_io_impede_publicacao_sem_expor_detalhes(self):
        with patch.object(politica, "LIBERACAO", self.ref), \
                patch.object(Path, "open", side_effect=PermissionError("privado")), \
                self.assertRaisesRegex(Recusa, "^inspecao_indisponivel$"):
            self.publicar()

    def test_registro_divergente_ou_arquivo_trocado(self):
        for ref in (replace(self.ref, url="https://example.invalid/outro"),
                    replace(self.ref, manifesto_sha256="0"*64),
                    replace(self.ref, executavel_sha256="0"*64)):
            with patch.object(politica, "LIBERACAO", ref), self.assertRaises(Recusa):
                self.publicar()
        # Mesmo conteúdo lógico, outra codificação. Somente o hash integral distingue.
        self.entradas[0] = ("main_qt", "s", b"fixture", 0)
        self.exe.write_bytes(empacotar(self.entradas))
        with patch.object(politica, "LIBERACAO", self.ref), \
                self.assertRaisesRegex(Recusa, "executavel_divergente"):
            self.publicar()

    def _construcao_simulada(self, saida, *, analisar_durante=None, empacotar_durante=None):
        dist = self.raiz / "dist"
        dist.mkdir(exist_ok=True)
        conf = {"distpath": str(dist)}
        analise = SimpleNamespace(scripts=[], pure=[], datas=[], binaries=[])

        def analisar(entradas, **opcoes):
            self.assertNotEqual(Path(entradas[0]).parent, self.raiz / "src")
            self.assertEqual({Path(n).name for n, _ in opcoes["datas"]},
                             {Path(n).name for n in RECURSOS} | {MARCA})
            if analisar_durante:
                analisar_durante(Path(entradas[0]), analise)
            return analise

        def escrever(*args, **kwargs):
            area = Path(conf["distpath"])
            self.assertNotEqual(area, dist)
            if empacotar_durante:
                empacotar_durante(area)
            (area / "SEAGBH.exe").write_bytes(saida)

        if os.name != "nt":
            # A simulação de build no Linux exercita o lote, sem alegar handles Windows.
            contexto = self.enterContext(patch.object(fluxo, "proteger_origens"))
            contexto.side_effect = lambda _: nullcontext(lambda __: None)

        ambiente = SimpleNamespace(platform="win32", version_info=(3, 12, 10), prefix="venv",
                                  base_prefix="python", maxsize=2**63-1)
        with patch.object(politica, "PLANO_BUILD", self.plano), \
                patch.object(fluxo, "sys", ambiente), \
                patch.object(fluxo.subprocess, "check_output", return_value=self.id.commit):
            try:
                return fluxo.construir(self.raiz, analisar, Mock(), escrever, conf)
            finally:
                self.assertEqual(conf["distpath"], str(dist))

    def test_construcao_simulada_so_promove_resultado_inspecionado(self):
        recibo = self._construcao_simulada(self.original)
        dist = self.raiz / "dist" / "equipalvo-validado"
        self.assertEqual((dist / "SEAGBH.exe").read_bytes(), self.original)
        self.assertIn(recibo.executavel_sha256, (dist / "inspecao-seg01a.json").read_text())
        self.assertEqual(list(self.raiz.glob(".seg01a-*")), [])
        with self.assertRaisesRegex(Recusa, "publicacao_sem_liberacao"):
            self.publicar()
        with patch.object(politica, "LIBERACAO", self.ref):
            publicado = fluxo.conferir_publicacao(
                dist / "SEAGBH.exe", self.id.versao, self.ref.url, recibo.executavel_sha256,
            )
        self.assertEqual(publicado, recibo)

    def test_construcao_simulada_contaminada_nao_promove_nada(self):
        # Um hook injetou uma entrada entre a Analysis e o empacotamento final.
        with self.assertRaisesRegex(Recusa, "categoria_privada"):
            self._construcao_simulada(empacotar(self.entradas + [("a/b.db", "x", b"X", 1)]))
        self.assertEqual(list((self.raiz / "dist").iterdir()), [])

    def test_spec_oficial_recusa_antes_da_analise(self):
        import sys
        from types import ModuleType

        raiz = Path(__file__).resolve().parents[2]
        config = ModuleType("PyInstaller.config")
        config.CONF = {}
        construir = Mock()
        escopo = dict(SPECPATH=str(raiz), Analysis=construir, PYZ=construir, EXE=construir)
        with patch.dict(sys.modules, {"PyInstaller.config": config}), \
                patch.object(sys, "path", sys.path.copy()), \
                self.assertRaisesRegex(SystemExit, "build_sem_plano_aprovado"):
            exec(compile((raiz / "SEAGBH.spec").read_bytes(), "SEAGBH.spec", "exec"), escopo)
        construir.assert_not_called()

    def _sem_promocao(self, *, limpeza_pendente=False):
        self.assertEqual(list((self.raiz / "dist").iterdir()), [])
        if not limpeza_pendente:
            self.assertEqual(list(self.raiz.glob(".seg01a-*")), [])

    def test_falha_ao_escrever_recibo_impede_promocao(self):
        gravar = fluxo._gravar

        def falhar(caminho, dados):
            if caminho.suffix == ".json":
                caminho.write_bytes(dados[:5])
                raise OSError("fixture")
            gravar(caminho, dados)

        with patch.object(fluxo, "_gravar", side_effect=falhar), self.assertRaises(OSError):
            self._construcao_simulada(self.original)
        self._sem_promocao()

    def test_falha_de_flush_impede_promocao(self):
        with patch.object(os, "fsync", side_effect=OSError("fixture")), self.assertRaises(OSError):
            self._construcao_simulada(self.original)
        self._sem_promocao()

    def test_copia_incompleta_ou_alterada_impede_promocao(self):
        gravar = fluxo._gravar
        for conteudo in (b"", b"X"*len(self.original)):
            with self.subTest(tamanho=len(conteudo)):
                def copiar(caminho, dados):
                    return gravar(caminho, conteudo if caminho.suffix == ".exe" else dados)

                with patch.object(fluxo, "_gravar", side_effect=copiar), \
                        self.assertRaisesRegex(Recusa, "^copia_divergente$"):
                    self._construcao_simulada(self.original)
                self._sem_promocao()

    def test_promocao_independe_de_suporte_a_hardlink(self):
        with patch.object(os, "link", side_effect=OSError("sem suporte")) as link:
            self._construcao_simulada(self.original)
        link.assert_not_called()
        self.assertEqual((self.raiz / "dist/equipalvo-validado/SEAGBH.exe").stat().st_nlink, 1)

    def test_falha_de_rename_remove_lote_e_permite_tentar_de_novo(self):
        with patch.object(Path, "rename", side_effect=PermissionError("fixture")), \
                self.assertRaises(PermissionError):
            self._construcao_simulada(self.original)
        self._sem_promocao()
        self._construcao_simulada(self.original)

    def test_preexistente_preservado(self):
        anterior = self.raiz / "dist/equipalvo-validado"
        anterior.mkdir(parents=True)
        arquivo = anterior / "SEAGBH.exe"
        arquivo.write_bytes(b"anterior")
        with self.assertRaisesRegex(Recusa, "^destino_nao_vazio$"):
            self._construcao_simulada(self.original)
        self.assertEqual(arquivo.read_bytes(), b"anterior")
        self.assertEqual(list(anterior.iterdir()), [arquivo])

    def test_falha_de_limpeza_do_build_antecede_promocao(self):
        limpar = fluxo.shutil.rmtree

        def falhar(caminho, *args, **kwargs):
            if Path(caminho).name.startswith(".seg01a-build-"):
                raise PermissionError("fixture")
            return limpar(caminho, *args, **kwargs)

        with patch.object(fluxo.shutil, "rmtree", side_effect=falhar), \
                self.assertRaises(PermissionError):
            self._construcao_simulada(self.original)
        self._sem_promocao(limpeza_pendente=True)
        self.assertEqual(list(self.raiz.glob(".seg01a-lote-*")), [])

    def test_falha_de_limpeza_do_lote_fica_fora_de_dist(self):
        limpar = fluxo.shutil.rmtree

        def falhar(caminho, *args, **kwargs):
            if Path(caminho).name.startswith(".seg01a-lote-"):
                raise PermissionError("fixture")
            return limpar(caminho, *args, **kwargs)

        with (patch.object(fluxo.shutil, "rmtree", side_effect=falhar),
              patch.object(Path, "rename", side_effect=PermissionError("fixture")),
              self.assertRaisesRegex(Recusa, "^limpeza_lote_pendente$")):
            self._construcao_simulada(self.original)
        self._sem_promocao(limpeza_pendente=True)
        self.assertEqual(len(list(self.raiz.glob(".seg01a-lote-*"))), 1)

    @unittest.skipUnless(os.name == "nt", "compartilhamento de handles Windows")
    def test_windows_fonte_e_dependencia_protegidas_durante_build(self):
        dependencia = self.raiz / "externo.dll"
        dependencia.write_bytes(b"inertes")
        self.plano = replace(self.plano, analise={
            ("binaries", "externo.dll"): ("BINARY", digest(b"inertes")),
        })

        def analisar(entrada, analise):
            self.assertEqual(entrada.read_bytes(), self.fontes["main_qt.py"])
            with self.assertRaises(PermissionError):
                entrada.write_bytes(b"outro")
            with self.assertRaises(PermissionError):
                entrada.parent.rename(entrada.parent.with_name("movida"))
            analise.binaries = [("externo.dll", str(dependencia), "BINARY")]

        def empacotar(area):
            codigo = """
from pathlib import Path
import sys

for nome in sys.argv[1:]:
    caminho = Path(nome)
    for operacao in (caminho.unlink, lambda: caminho.write_bytes(b"outro"),
                     lambda: caminho.rename(caminho.with_suffix(".movido"))):
        try:
            operacao()
        except PermissionError:
            continue
        raise SystemExit("compartilhamento inesperado")
"""
            subprocess.run(
                [sys.executable, "-I", "-B", "-S", "-c", codigo,
                 str(dependencia), str(area / "src/main_qt.py")],
                check=True, timeout=20, capture_output=True,
            )

        self._construcao_simulada(self.original, analisar_durante=analisar,
                                   empacotar_durante=empacotar)
        dependencia.write_bytes(b"liberada")
        self.assertEqual(dependencia.read_bytes(), b"liberada")

    @unittest.skipUnless(os.name == "nt", "compartilhamento de handles Windows")
    def test_windows_escritor_preexistente_recusado_e_handles_liberados(self):
        with self.exe.open("r+b"), proteger_origens() as proteger:
            with self.assertRaises(PermissionError):
                proteger(self.exe)
        with proteger_origens() as proteger:
            proteger(self.exe)
            with self.assertRaises(PermissionError):
                self.exe.rename(self.exe.with_suffix(".exe"))
        self.exe.rename(self.exe.with_suffix(".exe"))

    @unittest.skipUnless(os.name == "nt", "DACL Windows")
    def test_windows_lote_e_arvore_privados(self):
        import ctypes as c
        from ctypes import wintypes as w
        import re

        advapi = c.WinDLL("advapi32", use_last_error=True)
        kernel = c.WinDLL("kernel32", use_last_error=True)
        ponteiro = c.POINTER(c.c_void_p)
        consultar = advapi.GetNamedSecurityInfoW
        consultar.argtypes = [w.LPWSTR, w.DWORD, w.DWORD, *([ponteiro] * 5)]
        consultar.restype = w.DWORD
        converter = advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW
        converter.argtypes = [c.c_void_p, w.DWORD, w.DWORD, ponteiro, c.POINTER(w.DWORD)]
        converter.restype = w.BOOL
        liberar = kernel.LocalFree
        liberar.argtypes = [c.c_void_p]
        liberar.restype = c.c_void_p

        def ler_dacl(caminho):
            descritor, texto = c.c_void_p(), c.c_void_p()
            # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
            erro = consultar(str(caminho), 1, 5, None, None, None, None, c.byref(descritor))
            if erro:
                raise c.WinError(erro)
            try:
                if not converter(descritor, 1, 5, c.byref(texto), None):
                    raise c.WinError(c.get_last_error())
                dono, separador, dacl = c.wstring_at(texto).partition("D:")
                self.assertTrue(separador and dono.startswith("O:"), "descritor incompleto")
                return dono[2:], dacl
            finally:
                if texto:
                    liberar(texto)
                liberar(descritor)

        proprietario, _ = ler_dacl(self.raiz)
        permitidos = {proprietario, "OW", "SY", "BA", "S-1-3-4", "S-1-5-18", "S-1-5-32-544"}

        def testar_acl(origem, nomes):
            for caminho in (origem, *(origem / nome for nome in nomes)):
                dono, dacl = ler_dacl(caminho)
                regras = [ace.split(";") for ace in re.findall(r"\(([^()]*)\)", dacl)]
                self.assertTrue(dono == proprietario, "proprietário divergente")
                self.assertTrue(regras, "DACL sem regras")
                self.assertTrue(all(len(r) == 6 and r[0] in {"A", "D"} for r in regras))
                self.assertTrue(any(r[0] == "A" for r in regras), "DACL sem concessões")
                self.assertTrue(all(r[-1] in permitidos for r in regras if r[0] == "A"),
                                "DACL concede acesso fora da fronteira")

        self._construcao_simulada(
            self.original,
            analisar_durante=lambda p, _: testar_acl(p.parent, ("core", "core/versao.py")),
        )
        testar_acl(self.raiz / "dist/equipalvo-validado", ("SEAGBH.exe", "inspecao-seg01a.json"))


if __name__ == "__main__":
    unittest.main()
