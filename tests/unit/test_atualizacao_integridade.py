"""K70-U1: integração do fluxo de atualização só com conteúdo inerte."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from core import atualizacao as app
from core import _instalador_atualizacao as instalador


URL = "https://example.invalid/seagbh-inerte"
BINARIO_NOVO = b"somente uma fixture de dados"
BINARIO_ANTIGO = b"executavel anterior simulado"
ESPERADO = sha256(BINARIO_NOVO).hexdigest()
ANTERIOR = sha256(BINARIO_ANTIGO).hexdigest()
MANIFESTO = {"version": "999.0.0", "url": URL, "sha256": ESPERADO}


class Resposta(BytesIO):
    def __init__(self, corpo, tamanho=None):
        super().__init__(corpo)
        self.headers = {"Content-Length": str(len(corpo) if tamanho is None else tamanho)}

    def geturl(self):
        return URL


class AtualizacaoTest(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # O usuário do executor Windows pode ser diferente do dono de %TEMP%.
        # Exercitamos criação e DACL da área nova; isolamos os ancestrais do host.
        self.enterContext(patch.object(app, "_validar_ancestrais"))

    def test_manifestos_faltante_vazio_malformado_e_url_insegura(self):
        casos = [dict(MANIFESTO, sha256=valor) for valor in
                 (None, "", 123, False, "g" * 64, "0" * 63, "0" * 65, " " + ESPERADO)]
        casos.extend(({"version": "999.0.0", "url": URL}, dict(MANIFESTO, url="http://example.invalid/")))
        for dados in casos:
            with self.subTest(dados=dados):
                with patch.object(app, "urlopen", return_value=Resposta(json.dumps(dados).encode())), \
                     self.assertRaises(app.ErroAtualizacao) as erro:
                    app.verificar_atualizacao()
                self.assertEqual(erro.exception.codigo, "manifesto")
        with patch.object(app, "urlopen") as rede, self.assertRaises(app.ErroAtualizacao):
            app.baixar_atualizacao(URL, "", pasta=self.pasta)
        rede.assert_not_called()
        self.assertFalse(list(self.pasta.iterdir()))

    def test_consulta_distingue_manifesto_transporte_e_ausencia(self):
        with patch.object(app, "urlopen", side_effect=URLError("fixture")), \
             self.assertRaises(app.ErroAtualizacao) as erro:
            app.verificar_atualizacao()
        self.assertEqual(erro.exception.codigo, "transporte")
        for dados in (None, dict(MANIFESTO, version=app.__version__)):
            with patch.object(app, "urlopen", return_value=Resposta(json.dumps(dados).encode())):
                self.assertIsNone(app.verificar_atualizacao())
        with patch.object(app, "urlopen", return_value=Resposta(b"\xff")), \
             self.assertRaises(app.ErroAtualizacao) as erro:
            app.verificar_atualizacao()
        self.assertEqual(erro.exception.codigo, "manifesto")
        with patch.object(app, "urlopen", return_value=Resposta(
                json.dumps(dict(MANIFESTO, sha256=ESPERADO.upper())).encode())):
            self.assertEqual(app.verificar_atualizacao(), MANIFESTO)

    def test_download_rejeita_mesmo_tamanho_truncamento_e_falha_de_transporte(self):
        for bytes_falhos in (b"x" * len(BINARIO_NOVO), BINARIO_NOVO[:-1]):
            with self.subTest(bytes_falhos=bytes_falhos), patch.object(
                    app, "urlopen", return_value=Resposta(bytes_falhos, len(BINARIO_NOVO))), \
                 self.assertRaises(app.ErroAtualizacao) as erro:
                app.baixar_atualizacao(URL, ESPERADO, pasta=self.pasta)
            self.assertEqual(erro.exception.codigo, "integridade")
            self.assertFalse(list(self.pasta.iterdir()))
        with patch.object(app, "urlopen", side_effect=URLError("fixture")), \
             self.assertRaises(app.ErroAtualizacao) as erro:
            app.baixar_atualizacao(URL, ESPERADO, pasta=self.pasta)
        self.assertEqual(erro.exception.codigo, "transporte")
        self.assertFalse(list(self.pasta.iterdir()))

    def test_concorrencia_cria_areas_independentes_e_limpeza_limitada(self):
        with patch.object(app, "urlopen", side_effect=lambda *_, **__: Resposta(BINARIO_NOVO)):
            with ThreadPoolExecutor(2) as executor:
                a, b = list(executor.map(lambda _: app.baixar_atualizacao(
                    URL, ESPERADO, pasta=self.pasta), range(2)))
        self.assertNotEqual(a.caminho, b.caminho)
        for download in a, b:
            app._validar_area(download.caminho.parent)
            self.assertEqual(download.caminho.read_bytes(), BINARIO_NOVO)
        app.descartar_download(a)
        self.assertFalse(a.caminho.parent.exists())
        self.assertTrue(b.caminho.exists())

    def test_capacidade_recusada_bloqueia_download_sem_acessar_url(self):
        with patch.object(app, "_criar_area", side_effect=PermissionError), \
             patch.object(app, "urlopen") as rede, self.assertRaises(app.ErroAtualizacao) as erro:
            app.baixar_atualizacao(URL, ESPERADO, pasta=self.pasta)
        self.assertEqual(erro.exception.codigo, "armazenamento")
        rede.assert_not_called()


class InstalacaoTest(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.alvo = self.raiz / "alvo.bin"
        self.alvo.write_bytes(BINARIO_ANTIGO)
        self.area = self.raiz / "staging"
        self.area.mkdir()
        self.candidato = self.area / "candidato.exe"
        self.candidato.write_bytes(BINARIO_NOVO)
        self.anterior = self.area / "anterior.exe"
        self.lancar = Mock()

    @staticmethod
    def _troca(alvo, candidato, backup):
        alvo.rename(backup)
        candidato.rename(alvo)

    def _instalar(self, troca=None, aguardar=None):
        instalador._instalar(self.area, self.alvo, ESPERADO, ANTERIOR,
                             lancar=self.lancar, substituir=troca or self._troca,
                             aguardar=aguardar or Mock(), tentativas=2)

    def test_mudanca_entre_download_e_instalacao_recusa_troca(self):
        self.candidato.write_bytes(b"a" * len(BINARIO_NOVO))
        troca = Mock()
        with self.assertRaises(app.ErroAtualizacao) as erro:
            self._instalar(troca)
        self.assertEqual(erro.exception.codigo, "integridade")
        troca.assert_not_called()
        self.lancar.assert_not_called()
        self.assertEqual(self.alvo.read_bytes(), BINARIO_ANTIGO)

    def test_revalida_o_snapshot_nas_tentativas_de_executavel_em_uso(self):
        erro_uso = OSError()
        erro_uso.winerror = 32
        troca = Mock(side_effect=erro_uso)
        with self.assertRaises(app.ErroAtualizacao) as erro:
            self._instalar(troca, aguardar=lambda _: self.candidato.write_bytes(b"mudou"))
        self.assertEqual(erro.exception.codigo, "integridade")
        troca.assert_called_once()
        self.lancar.assert_not_called()
        self.assertEqual(self.alvo.read_bytes(), BINARIO_ANTIGO)

    def test_instalacao_nao_substitui_simultaneamente_e_preserva_backup(self):
        iniciou, prosseguir = Event(), Event()

        def troca(*args):
            iniciou.set()
            if not prosseguir.wait(5):
                raise RuntimeError("timeout fixture")
            self._troca(*args)

        with ThreadPoolExecutor(1) as executor:
            futuro = executor.submit(self._instalar, troca)
            try:
                self.assertTrue(iniciou.wait(5))
                with self.assertRaises(app.ErroAtualizacao) as erro:
                    self._instalar()
                self.assertEqual(erro.exception.codigo, "em_andamento")
            finally:
                prosseguir.set()
            futuro.result(timeout=5)
        self.assertEqual(self.alvo.read_bytes(), BINARIO_NOVO)
        self.assertEqual(self.anterior.read_bytes(), BINARIO_ANTIGO)
        self.lancar.assert_called_once_with(self.alvo, "--updated")

    def test_falha_de_troca_com_backup_restaura_so_alvo_ausente(self):
        for concorrente in (None, b"alteracao independente"):
            def troca(alvo, candidato, backup):
                alvo.rename(backup)
                if concorrente is not None:
                    alvo.write_bytes(concorrente)
                raise OSError("troca parcial fixture")

            with self.subTest(concorrente=concorrente), self.assertRaises(app.ErroAtualizacao):
                self._instalar(troca)
            self.assertEqual(self.alvo.read_bytes(), concorrente or BINARIO_ANTIGO)
            self.assertEqual(self.anterior.read_bytes(), BINARIO_ANTIGO)
            self.anterior.unlink()
        self.lancar.assert_not_called()

    def test_reinicio_falho_preserva_executavel_anterior_para_recuperacao(self):
        self.lancar.side_effect = OSError
        with self.assertRaises(app.ErroAtualizacao) as erro:
            self._instalar()
        self.assertEqual(erro.exception.codigo, "reinicio")
        self.assertEqual(self.alvo.read_bytes(), BINARIO_NOVO)
        self.assertEqual(self.anterior.read_bytes(), BINARIO_ANTIGO)

    def test_capacidade_sem_binario_congelado_nao_agenda(self):
        with self.assertRaises(app.ErroAtualizacao) as erro:
            app.aplicar_atualizacao(app.Download(self.candidato, ESPERADO))
        self.assertEqual(erro.exception.codigo, "plataforma")

    @unittest.skipUnless(os.name == "nt", "Handle exclusivo de remoção só no Windows")
    def test_replacefile_windows_aguarda_liberacao_sem_executar_arquivo(self):
        import ctypes
        from ctypes.wintypes import DWORD, HANDLE, LPCWSTR, LPVOID
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        criar = kernel.CreateFileW
        criar.argtypes = [LPCWSTR, DWORD, DWORD, LPVOID, DWORD, DWORD, HANDLE]
        criar.restype = HANDLE
        kernel.CloseHandle.argtypes = [HANDLE]
        kernel.CloseHandle.restype = ctypes.c_int
        # Permite leitura, sem FILE_SHARE_DELETE: imita a retenção do nome.
        handle = criar(str(self.alvo), 0x80000000, 1, None, 3, 0x80, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        liberou = []

        def aguardar(_):
            self.assertEqual(self.alvo.read_bytes(), BINARIO_ANTIGO)
            self.assertTrue(kernel.CloseHandle(handle))
            liberou.append(True)

        try:
            self._instalar(instalador._substituir, aguardar=aguardar)
        finally:
            if not liberou:
                kernel.CloseHandle(handle)
        self.assertEqual(liberou, [True])
        self.assertEqual(self.anterior.read_bytes(), BINARIO_ANTIGO)
        self.assertEqual(self.alvo.read_bytes(), BINARIO_NOVO)
        self.lancar.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "ReplaceFileW disponível só no Windows")
    def test_replacefile_real_windows_com_arquivos_inertes_sem_lancar(self):
        self._instalar(instalador._substituir)
        self.assertEqual(self.alvo.read_bytes(), BINARIO_NOVO)
        self.assertEqual(self.anterior.read_bytes(), BINARIO_ANTIGO)
        self.lancar.assert_called_once_with(self.alvo, "--updated")


@unittest.skipUnless(os.name == "nt", "Modo worker suportado exclusivamente no Windows")
class InicioWorkerTest(unittest.TestCase):
    def test_pedidos_e_areas_invalidos_avisam_sem_efeito_e_sem_vazar_detalhes(self):
        casos = ("area", "executavel", "ausente", "json", "tamanho", "formato", "digest",
                 "identidade", "ancestral")
        with tempfile.TemporaryDirectory() as raiz:
            area = Path(raiz)
            for caso in casos:
                with self.subTest(caso=caso):
                    worker = area / ("CANARY.exe" if caso == "executavel" else "worker.exe")
                    worker.write_bytes(BINARIO_ANTIGO)
                    pedido = area / "pedido.json"
                    pedido.unlink(missing_ok=True)
                    dados = {"nome": "SEAGBH.exe", "esperado": ESPERADO, "anterior": ANTERIOR}
                    if caso == "digest":
                        dados["esperado"] = "CANARY"
                    if caso == "identidade":
                        dados["anterior"] = ESPERADO
                    if caso == "formato":
                        dados["nome"] = "CANARY/CAMINHO.exe"
                    if caso == "json":
                        pedido.write_bytes(b"{CANARY")
                    elif caso == "tamanho":
                        pedido.write_bytes(json.dumps(dados).encode() + b" " * 2049)
                    elif caso != "ausente":
                        pedido.write_text(json.dumps(dados), encoding="utf8")
                    with (
                        patch.object(sys, "frozen", True, create=True),
                        patch.object(sys, "executable", str(worker)),
                        patch.object(instalador, "_validar_area",
                                     side_effect=PermissionError("CANARY") if caso == "area" else None),
                        patch.object(instalador, "_validar_ancestrais",
                                     side_effect=PermissionError("CANARY") if caso == "ancestral" else None),
                        patch.object(instalador, "_instalar") as aplicar,
                        patch.object(instalador, "_mostrar_mensagem", create=True) as mensagem,
                    ):
                        self.assertEqual(instalador.executar_worker(), 1)
                    aplicar.assert_not_called()
                    mensagem.assert_called_once()
                    self.assertIn("Nenhum executável foi substituído", mensagem.call_args.args[0])
                    self.assertNotIn("CANARY", mensagem.call_args.args[0])
                    self.assertNotIn(str(area), mensagem.call_args.args[0])
                    self.assertFalse((area / "resultado.json").exists())


class AutenticidadeContratoTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticidade as contrato
        self.c = contrato
        self.escopo = contrato.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.piso = contrato.PisoAtualizacao(self.escopo, 7)
        self.custom = dict(produto="equipalvo", canal="estavel", plataforma="windows",
                           arquitetura="amd64", sequencia=8)
        self.alvo = "estavel/windows/amd64/equipalvo.exe"
        self.digest = sha256(b"fixture inerte").hexdigest()

    def avaliar(self, **alteracoes):
        dados = dict(escopo=self.escopo, caminho_esperado=self.alvo, piso=self.piso,
                     caminho=self.alvo, comprimento=14, sha256=self.digest, custom=self.custom)
        dados.update(alteracoes)
        return self.c.avaliar_contrato(**dados)

    def recusar(self, codigo, **alteracoes):
        with self.assertRaises(self.c.ErroContratoAtualizacao) as erro:
            self.avaliar(**alteracoes)
        self.assertEqual(str(erro.exception), codigo)

    def test_contrato_compativel_nao_avanca_estado(self):
        alvo = self.avaliar()
        self.assertEqual(alvo, self.c.AlvoCandidato(self.escopo, self.alvo, 8, 14, self.digest))
        self.assertEqual(self.piso.sequencia, 7)
        self.custom["sequencia"] = 9
        self.assertEqual(alvo.sequencia, 8)

    def test_replay_downgrade_e_limites(self):
        for n in (1, 6, 7):
            with self.subTest(n=n):
                self.recusar("replay_ou_downgrade", custom=dict(self.custom, sequencia=n))
        for n in (0, -1, True, 8.0, "8", None, 2**63):
            with self.subTest(n=n):
                self.recusar("sequencia", custom=dict(self.custom, sequencia=n))
        self.assertEqual(self.avaliar(custom=dict(self.custom, sequencia=2**63-1)).sequencia,
                         2**63-1)
        self.assertEqual(self.avaliar(piso=self.c.PisoAtualizacao(self.escopo, 0)).sequencia, 8)

    def test_isolamento_entre_produtos_canais_e_plataformas(self):
        for campo in ("produto", "canal", "plataforma", "arquitetura"):
            for valor in ("outro", True, None):
                with self.subTest(campo=campo, valor=valor):
                    self.recusar("escopo", custom=dict(self.custom, **{campo: valor}))
        outro = self.c.EscopoAtualizacao("equipalvo", "beta", "windows", "amd64")
        self.recusar("estado_local", piso=self.c.PisoAtualizacao(outro, 0))
        self.recusar("estado_local", piso=None)

    def test_alvo_logico_exato_sem_alias_ou_travessia(self):
        for caminho in (self.alvo.upper(), "../equipalvo.exe", "/" + self.alvo,
                        "estavel//equipalvo.exe", "C:/equipalvo.exe", "a\\b.exe",
                        "a/%2e%2e/b.exe", "a/b.exe.", None):
            with self.subTest(caminho=caminho):
                self.recusar("alvo", caminho=caminho)
        self.recusar("escopo_local", caminho_esperado="../equipalvo.exe")

    def test_comprimento_e_digest_estritos(self):
        for n in (0, -1, True, 14.0, "14", None, 1024**3+1):
            with self.subTest(n=n):
                self.recusar("integridade", comprimento=n)
        self.assertEqual(self.avaliar(comprimento=1024**3).comprimento, 1024**3)
        for digest in (None, True, "", "g"*64, "a"*63, "a"*65, self.digest.upper()):
            with self.subTest(digest=digest):
                self.recusar("integridade", sha256=digest)

    def test_custom_ausente_extra_e_formato_errado(self):
        for custom in (None, [], {}, dict(self.custom, url="https://example.invalid/"),
                       {k: v for k, v in self.custom.items() if k != "sequencia"}):
            with self.subTest(custom=custom):
                self.recusar("metadados", custom=custom)

    def test_estado_local_invalido_nao_tem_fallback(self):
        for n in (-1, True, "7", 2**63, None):
            with self.subTest(n=n), self.assertRaises(self.c.ErroContratoAtualizacao):
                self.c.PisoAtualizacao(self.escopo, n)
        for canal in ("", "ESTAVEL", "a/b", None):
            with self.subTest(canal=canal), self.assertRaises(self.c.ErroContratoAtualizacao):
                self.c.EscopoAtualizacao("equipalvo", canal, "windows", "amd64")


class TransacaoAutenticidadeTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticidade as c
        from core import atualizacao_transacao as t
        self.c, self.t = c, t
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.caminho = "estavel/windows/amd64/equipalvo.exe"
        self.a = t.IdentidadeBytes(10, "a" * 64)
        self.n = t.IdentidadeBytes(20, "b" * 64)
        self.x = t.IdentidadeBytes(30, "c" * 64)
        self.e = t.EstadoTransacao(c.PisoAtualizacao(self.escopo, 7), self.caminho, self.a)
        self.id = "1" * 32
        self.alvo = self.candidato()

    def candidato(self, **alteracoes):
        dados = dict(escopo=self.escopo, caminho=self.caminho, sequencia=8,
                     comprimento=self.n.comprimento, sha256=self.n.sha256)
        dados.update(alteracoes)
        return self.c.AlvoCandidato(**dados)

    def preparar(self):
        return self.t.preparar(self.e, self.id, self.alvo)

    def test_preparar_eleva_piso_sem_mudar_instalado(self):
        p = self.preparar()
        self.assertEqual(p.piso.sequencia, 8)
        self.assertEqual(self.e.piso.sequencia, 7)
        self.assertEqual(p.instalado, self.a)
        self.assertEqual(p.pendente.candidato, self.alvo)
        self.assertEqual(p.pendente.piso_anterior, self.e.piso)

    def test_replay_downgrade_e_escopo_invalido(self):
        outro = self.c.EscopoAtualizacao("equipalvo", "beta", "windows", "amd64")
        for alvo in (self.candidato(sequencia=7), self.candidato(sequencia=6),
                     self.candidato(sequencia=True), self.candidato(escopo=outro),
                     self.candidato(caminho="outro.exe"), self.candidato(comprimento=0),
                     self.candidato(sha256=self.a.sha256)):
            with self.subTest(alvo=alvo), self.assertRaises(ValueError):
                self.t.preparar(self.e, self.id, alvo)

    def test_transacao_pendente_bloqueia_nova_sequencia(self):
        p = self.preparar()
        with self.assertRaises(self.t.ErroTransacaoAtualizacao):
            self.t.preparar(p, "2" * 32, self.candidato(sequencia=9))

    def test_registro_diferente_nao_pode_retomar(self):
        p = self.preparar()
        outro = self.t.preparar(self.e, "2" * 32, self.alvo).pendente
        o = self.t.ObservacaoArquivos(self.a, None, self.n)
        with self.assertRaises(self.t.ErroTransacaoAtualizacao):
            self.t.avaliar_recuperacao(p, outro, o)
        alterado = self.t.preparar(self.e, self.id, self.candidato(comprimento=21)).pendente
        with self.assertRaises(self.t.ErroTransacaoAtualizacao):
            self.t.avaliar_recuperacao(p, alterado, o)

    def test_matriz_recuperacao(self):
        p = self.preparar()
        t, r = self.t, self.t.Recuperacao
        for instalado, backup, snapshot, esperado in (
            (self.a, None, self.n, r.REPETIR_MESMA),
            (self.a, self.a, None, r.ANTERIOR_PRESENTE),
            (self.n, self.a, None, r.CANDIDATO_PRESENTE),
            (None, self.a, self.n, r.RESTAURAR_ANTERIOR),
            (self.n, None, None, r.INTERVENCAO),
            (self.x, self.a, self.n, r.INTERVENCAO),
            (self.a, self.x, self.n, r.INTERVENCAO),
            (self.a, self.a, self.x, r.INTERVENCAO),
            (None, None, self.n, r.INTERVENCAO),
        ):
            with self.subTest(instalado=instalado, backup=backup, snapshot=snapshot):
                o = t.ObservacaoArquivos(instalado, backup, snapshot)
                self.assertIs(t.avaliar_recuperacao(p, p.pendente, o), esperado)

    def test_confirmacao_exige_candidato_e_backup(self):
        p = self.preparar()
        t = self.t
        for o in (t.ObservacaoArquivos(self.a, None, self.n),
                  t.ObservacaoArquivos(self.n, None, None),
                  t.ObservacaoArquivos(None, self.a, self.n)):
            with self.subTest(o=o), self.assertRaises(t.ErroTransacaoAtualizacao):
                t.encerrar(p, p.pendente, o, confirmar_candidato=True)
        f = t.encerrar(p, p.pendente, t.ObservacaoArquivos(self.n, self.a, None),
                       confirmar_candidato=True)
        self.assertIsNone(f.pendente)
        self.assertEqual(f.instalado, self.n)
        self.assertEqual(f.piso, p.piso)

    def test_rollback_local_nao_reduz_piso(self):
        p = self.preparar()
        t = self.t
        with self.assertRaises(t.ErroTransacaoAtualizacao):
            t.encerrar(p, p.pendente, t.ObservacaoArquivos(None, self.a, self.n),
                       confirmar_candidato=False)
        f = t.encerrar(p, p.pendente, t.ObservacaoArquivos(self.a, self.a, self.n),
                       confirmar_candidato=False)
        self.assertEqual(f.instalado, self.a)
        self.assertEqual(f.piso.sequencia, 8)
        self.assertIsNone(f.pendente)
        with self.assertRaises(ValueError):
            t.preparar(f, "2" * 32, self.alvo)
        novo = t.preparar(f, "2" * 32, self.candidato(sequencia=9))
        self.assertEqual(novo.piso.sequencia, 9)

    def test_estado_corrompido_e_observacao_invalida(self):
        p = self.preparar()
        t = self.t
        with self.assertRaises(t.ErroTransacaoAtualizacao):
            t.EstadoTransacao(self.e.piso, self.caminho, self.a, p.pendente)
        with self.assertRaises(t.ErroTransacaoAtualizacao):
            t.EstadoTransacao(p.piso, self.caminho, self.x, p.pendente)
        with self.assertRaises(t.ErroTransacaoAtualizacao):
            t.ObservacaoArquivos(False, None, None)
        for n in (True, 0, 1024**3+1):
            with self.subTest(n=n), self.assertRaises(t.ErroTransacaoAtualizacao):
                t.IdentidadeBytes(n, self.n.sha256)
        with self.assertRaises(t.ErroTransacaoAtualizacao):
            t.preparar(self.e, "0" * 32, self.alvo)

    def test_encerrada_nao_pode_ser_retomada(self):
        p = self.preparar()
        t = self.t
        o = t.ObservacaoArquivos(self.a, None, None)
        f = t.encerrar(p, p.pendente, o, confirmar_candidato=False)
        with self.assertRaises(t.ErroTransacaoAtualizacao):
            t.avaliar_recuperacao(f, p.pendente, o)


class DiarioAutenticidadeTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticidade as c
        from core import atualizacao_transacao as t
        from core import atualizacao_diario as d
        self.c, self.t, self.d = c, t, d
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.arquivo = self.pasta / "estado-atualizacao.sqlite3"
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.caminho = "estavel/windows/amd64/equipalvo.exe"
        self.anterior = t.IdentidadeBytes(10, "a" * 64)
        self.candidato = c.AlvoCandidato(self.escopo, self.caminho, 8, 20, "b" * 64)
        self.estado = t.EstadoTransacao(c.PisoAtualizacao(self.escopo, 7), self.caminho,
                                       self.anterior)
        self.diario = self.abrir()

    def abrir(self):
        return self.d.DiarioAtualizacao(self.pasta, self.escopo, self.caminho)

    def preparar(self):
        return self.diario.preparar(self.diario.inicializar(self.estado), self.candidato)

    def sql(self, comando, parametros=()):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.arquivo)) as db, db:
            db.execute(comando, parametros)

    def filho(self, codigo, *argumentos):
        import subprocess
        raiz = str(Path(__file__).resolve().parents[2] / "src")
        return subprocess.run([sys.executable, "-B", "-c", codigo, raiz,
                               str(self.pasta), *argumentos], capture_output=True,
                              text=True, timeout=30)

    def test_bootstrap_explicito_e_criacao_exclusiva(self):
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^ausente$"):
            self.diario.ler()
        self.assertFalse(self.arquivo.exists())
        inicial = self.diario.inicializar(self.estado)
        self.assertEqual(inicial.revisao, 0)
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^criacao_exclusiva$"):
            self.abrir().inicializar(self.estado)
        self.assertEqual(self.abrir().ler(), inicial)
        self.arquivo.unlink()
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^ausente$"):
            self.abrir().ler()
        self.assertFalse(self.arquivo.exists())

    def test_reabertura_e_encerramento_duravel(self):
        p = self.preparar()
        self.assertEqual(self.abrir().ler(), p)
        self.assertEqual(p.estado.piso.sequencia, 8)
        self.assertEqual(p.estado.instalado, self.anterior)
        o = self.t.ObservacaoArquivos(p.estado.pendente.novo, self.anterior, None)
        f = self.abrir().encerrar(p, p.estado.pendente, o, confirmar_candidato=True)
        self.assertEqual(f.revisao, 2)
        self.assertEqual(f.estado.instalado, p.estado.pendente.novo)
        self.assertIsNone(f.estado.pendente)
        self.assertEqual(self.abrir().ler(), f)

    def test_rollback_persiste_piso_e_recusa_replay(self):
        p = self.preparar()
        o = self.t.ObservacaoArquivos(self.anterior, None, None)
        f = self.diario.encerrar(p, p.estado.pendente, o, confirmar_candidato=False)
        self.assertEqual(f.estado.piso.sequencia, 8)
        self.assertEqual(f.estado.instalado, self.anterior)
        with self.assertRaises(ValueError):
            self.abrir().preparar(f, self.candidato)
        self.assertEqual(self.abrir().ler(), f)

    def test_cas_e_registro_integro(self):
        inicial = self.diario.inicializar(self.estado)
        p = self.diario.preparar(inicial, self.candidato)
        novo = self.c.AlvoCandidato(self.escopo, self.caminho, 9, 30, "c" * 64)
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^revisao_desatualizada$"):
            self.abrir().preparar(inicial, novo)
        with self.assertRaises(ValueError):
            self.abrir().preparar(p, novo)
        falso = self.t.preparar(self.estado, "1" * 32, self.candidato).pendente
        o = self.t.ObservacaoArquivos(self.anterior, None, None)
        with self.assertRaises(self.t.ErroTransacaoAtualizacao):
            self.abrir().encerrar(p, falso, o, confirmar_candidato=False)
        self.assertEqual(self.abrir().ler(), p)

    def test_id_historico_nao_reutilizavel(self):
        from uuid import UUID
        p = self.preparar()
        o = self.t.ObservacaoArquivos(self.anterior, None, None)
        f = self.diario.encerrar(p, p.estado.pendente, o, confirmar_candidato=False)
        novo = self.c.AlvoCandidato(self.escopo, self.caminho, 9, 30, "c" * 64)
        with patch.object(self.d, "uuid4", return_value=UUID(hex=p.estado.pendente.identificador)):
            with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^identificador_reutilizado$"):
                self.abrir().preparar(f, novo)
        self.assertEqual(self.abrir().ler(), f)

    def test_dois_processos_com_mesma_revisao(self):
        self.diario.inicializar(self.estado)
        codigo = """
import sys
sys.path.insert(0, sys.argv[1])
from core.atualizacao_autenticidade import EscopoAtualizacao, PisoAtualizacao, AlvoCandidato
from core.atualizacao_transacao import EstadoTransacao, IdentidadeBytes
from core.atualizacao_diario import DiarioAtualizacao, LeituraDiario, ErroDiarioAtualizacao
e = EscopoAtualizacao('equipalvo', 'estavel', 'windows', 'amd64')
p = 'estavel/windows/amd64/equipalvo.exe'
a = IdentidadeBytes(10, 'a' * 64)
j = DiarioAtualizacao(sys.argv[2], e, p)
base = LeituraDiario(0, EstadoTransacao(PisoAtualizacao(e, 7), p, a))
try:
    j.preparar(base, AlvoCandidato(e, p, int(sys.argv[3]), 20, 'b' * 64))
except ErroDiarioAtualizacao as erro:
    if str(erro) != 'revisao_desatualizada':
        raise
    sys.exit(3)
"""
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = [pool.submit(self.filho, codigo, str(n)) for n in (8, 9)]
            resultados = [f.result() for f in (a, b)]
        self.assertEqual(sorted(r.returncode for r in resultados), [0, 3],
                         [r.stderr for r in resultados])
        vencedor = self.abrir().ler()
        self.assertEqual(vencedor.revisao, 1)
        self.assertIn(vencedor.estado.piso.sequencia, (8, 9))
        self.assertIsNotNone(vencedor.estado.pendente)

    def test_commit_bloqueado_por_leitor_nao_avanca_estado(self):
        import sqlite3
        from contextlib import closing
        inicial = self.diario.inicializar(self.estado)
        with closing(sqlite3.connect(self.arquivo, isolation_level=None)) as leitor:
            leitor.execute("BEGIN")
            leitor.execute("SELECT * FROM eventos").fetchall()
            with patch.object(self.d, "_TIMEOUT", 0.05):
                with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^sqlite:SQLITE_BUSY"):
                    self.abrir().preparar(inicial, self.candidato)
            leitor.rollback()
        self.assertEqual(self.abrir().ler(), inicial)
        self.assertEqual(self.abrir().preparar(inicial, self.candidato).revisao, 1)

    def test_morte_processo_antes_de_commit(self):
        inicial = self.diario.inicializar(self.estado)
        codigo = """
import os, sqlite3, sys
from pathlib import Path
p = Path(sys.argv[2]) / 'estado-atualizacao.sqlite3'
db = sqlite3.connect(p, isolation_level=None)
db.execute('BEGIN IMMEDIATE')
db.execute('INSERT INTO eventos VALUES (?,?,?,?)', (1, 'preparar', '1'*32, '[8,20,"'+'b'*64+'"]'))
os._exit(41)
"""
        r = self.filho(codigo)
        self.assertEqual(r.returncode, 41, r.stderr)
        self.assertEqual(self.abrir().ler(), inicial)
        self.assertEqual(self.abrir().preparar(inicial, self.candidato).revisao, 1)

    def test_morte_processo_depois_de_commit(self):
        self.diario.inicializar(self.estado)
        codigo = """
import os, sys
sys.path.insert(0, sys.argv[1])
from core.atualizacao_autenticidade import EscopoAtualizacao, AlvoCandidato
from core.atualizacao_diario import DiarioAtualizacao
e = EscopoAtualizacao('equipalvo', 'estavel', 'windows', 'amd64')
p = 'estavel/windows/amd64/equipalvo.exe'
j = DiarioAtualizacao(sys.argv[2], e, p)
j.preparar(j.ler(), AlvoCandidato(e, p, 8, 20, 'b'*64))
os._exit(42)
"""
        r = self.filho(codigo)
        self.assertEqual(r.returncode, 42, r.stderr)
        p = self.abrir().ler()
        self.assertEqual(p.revisao, 1)
        self.assertEqual(p.estado.piso.sequencia, 8)
        self.assertEqual(p.estado.pendente.candidato, self.candidato)

    def test_historico_com_lacuna_recusado(self):
        p = self.preparar()
        o = self.t.ObservacaoArquivos(self.anterior, None, None)
        self.diario.encerrar(p, p.estado.pendente, o, confirmar_candidato=False)
        self.sql("DELETE FROM eventos WHERE revisao=1")
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^historico_invalido$"):
            self.abrir().ler()

    def test_historico_com_downgrade_recusado(self):
        self.preparar()
        self.sql("UPDATE eventos SET dados=? WHERE revisao=1", ('[7,20,"' + "b"*64 + '"]',))
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^historico_invalido$"):
            self.abrir().ler()

    def test_versao_esquema_e_escopo_incorretos(self):
        inicial = self.diario.inicializar(self.estado)
        outro = self.c.EscopoAtualizacao("equipalvo", "beta", "windows", "amd64")
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^historico_invalido$"):
            self.d.DiarioAtualizacao(self.pasta, outro, self.caminho).ler()
        self.sql("PRAGMA user_version=2")
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^versao_ou_aplicacao$"):
            self.abrir().ler()
        self.sql("PRAGMA user_version=1")
        self.assertEqual(self.abrir().ler(), inicial)
        self.sql("CREATE TABLE estranha (x INTEGER)")
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^esquema$"):
            self.abrir().ler()

    def test_arquivo_corrompido_nao_reinicializado(self):
        original = b"arquivo corrompido e inerte"
        self.arquivo.write_bytes(original)
        with self.assertRaises(self.d.ErroDiarioAtualizacao):
            self.abrir().ler()
        with self.assertRaises(self.d.ErroDiarioAtualizacao):
            self.abrir().inicializar(self.estado)
        self.assertEqual(self.arquivo.read_bytes(), original)

    def test_journal_orfao_impede_bootstrap(self):
        journal = self.arquivo.with_name(self.arquivo.name + "-journal")
        journal.write_bytes(b"fixture")
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^journal_existente$"):
            self.diario.inicializar(self.estado)
        self.assertFalse(self.arquivo.exists())
        self.assertEqual(journal.read_bytes(), b"fixture")


class AncoraAutenticidadeTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticidade as c
        from core import atualizacao_transacao as t
        from core import atualizacao_diario as d
        from core import atualizacao_ancora as a
        self.c, self.t, self.d, self.a = c, t, d, a
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.arquivo = self.pasta / "estado-atualizacao.sqlite3"
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.caminho = "estavel/windows/amd64/equipalvo.exe"
        self.anterior = t.IdentidadeBytes(10, "a" * 64)
        self.estado = t.EstadoTransacao(c.PisoAtualizacao(self.escopo, 7), self.caminho,
                                       self.anterior)
        self.alvo = c.AlvoCandidato(self.escopo, self.caminho, 8, 20, "b" * 64)
        self.diario = d.DiarioAtualizacao(self.pasta, self.escopo, self.caminho)
        self.inicial = self.diario.inicializar(self.estado)
        self.inscricao = "1" * 32

    def comparar(self, local, remoto):
        return self.a.comparar_ancora(self.inscricao, local,
                                      self.a.AncoraObservada(self.inscricao, remoto))

    def preparar(self):
        return self.diario.preparar(self.inicial, self.alvo)

    def test_marco_estavel_e_vinculado_ao_estado(self):
        import sqlite3
        from contextlib import closing
        a = self.diario.marco()
        self.assertEqual(a.revisao, 0)
        self.assertEqual(a.piso, self.estado.piso)
        self.assertEqual(a.caminho, self.caminho)
        with closing(sqlite3.connect(self.arquivo)) as db:
            db.execute("VACUUM")
        reaberto = self.d.DiarioAtualizacao(self.pasta, self.escopo, self.caminho)
        self.assertEqual(reaberto.marco(), a)
        self.assertIs(self.comparar(a, a), self.a.ComparacaoAncora.COINCIDENTE)

    def test_digest_canonico_com_vetor_conhecido(self):
        from hashlib import sha256
        linha = b'[0,"bootstrap","","[[\\"equipalvo\\",\\"estavel\\",\\"windows\\",\\"amd64\\"],\\"estavel/windows/amd64/equipalvo.exe\\",7,[10,\\"' + b'a' * 64 + b'\\"]]"]\n'
        esperado = sha256(b"equipalvo:diario:v1\n" + linha).hexdigest()
        self.assertEqual(self.diario.marco().sha256_historico, esperado)

    def test_restauracao_de_banco_antigo_detectada(self):
        antigo = self.arquivo.read_bytes()
        self.preparar()
        externo = self.diario.marco()
        self.arquivo.write_bytes(antigo)
        local = self.diario.marco()
        self.assertEqual(local.revisao, 0)
        self.assertEqual(local.piso.sequencia, 7)
        self.assertIs(self.comparar(local, externo), self.a.ComparacaoAncora.LOCAL_ANTERIOR)

    def test_truncamento_valido_detectado_apos_rollback(self):
        import sqlite3
        from contextlib import closing
        p = self.preparar()
        o = self.t.ObservacaoArquivos(self.anterior, None, None)
        f = self.diario.encerrar(p, p.estado.pendente, o, confirmar_candidato=False)
        externo = self.diario.marco()
        with closing(sqlite3.connect(self.arquivo)) as db, db:
            db.execute("DELETE FROM eventos WHERE revisao=2")
        local = self.diario.marco()
        self.assertEqual(local.piso, f.estado.piso)
        self.assertIs(self.comparar(local, externo), self.a.ComparacaoAncora.LOCAL_ANTERIOR)

    def test_mesma_revisao_piso_e_estado_com_historico_diferente(self):
        from uuid import UUID
        with tempfile.TemporaryDirectory() as pasta:
            outro = self.d.DiarioAtualizacao(Path(pasta), self.escopo, self.caminho)
            inicial = outro.inicializar(self.estado)
            o = self.t.ObservacaoArquivos(self.anterior, None, None)
            with patch.object(self.d, "uuid4", return_value=UUID(hex="2" * 32)):
                p = self.preparar()
            with patch.object(self.d, "uuid4", return_value=UUID(hex="3" * 32)):
                q = outro.preparar(inicial, self.alvo)
            f = self.diario.encerrar(p, p.estado.pendente, o, confirmar_candidato=False)
            g = outro.encerrar(q, q.estado.pendente, o, confirmar_candidato=False)
            self.assertEqual(f, g)
            local, remoto = self.diario.marco(), outro.marco()
            self.assertNotEqual(local.sha256_historico, remoto.sha256_historico)
            self.assertIs(self.comparar(local, remoto), self.a.ComparacaoAncora.HISTORICO_DIVERGENTE)

    def test_local_adiantado_nao_e_aprovado(self):
        antigo = self.diario.marco()
        self.preparar()
        self.assertIs(self.comparar(self.diario.marco(), antigo),
                      self.a.ComparacaoAncora.LOCAL_ADIANTADO)

    def test_ancora_indisponivel_nao_e_bootstrap(self):
        local = self.diario.marco()
        self.assertIs(self.a.comparar_ancora(self.inscricao, local, None),
                      self.a.ComparacaoAncora.INDISPONIVEL)
        self.assertEqual(self.diario.marco(), local)

    def test_vinculo_escopo_e_caminho_incorretos(self):
        from dataclasses import replace
        local = self.diario.marco()
        c = self.a.ComparacaoAncora
        self.assertIs(self.a.comparar_ancora(self.inscricao, local,
                       self.a.AncoraObservada("2" * 32, local)), c.VINCULO_DIVERGENTE)
        outro = self.c.EscopoAtualizacao("equipalvo", "beta", "windows", "amd64")
        self.assertIs(self.comparar(local, replace(local, piso=self.c.PisoAtualizacao(outro, 7))),
                      c.VINCULO_DIVERGENTE)
        self.assertIs(self.comparar(local, replace(local, caminho="outro.exe")), c.VINCULO_DIVERGENTE)

    def test_mesma_revisao_piso_ou_hash_divergente(self):
        from dataclasses import replace
        local = self.diario.marco()
        c = self.a.ComparacaoAncora
        self.assertIs(self.comparar(local, replace(local, piso=self.c.PisoAtualizacao(self.escopo, 8))),
                      c.HISTORICO_DIVERGENTE)
        self.assertIs(self.comparar(local, replace(local, sha256_historico="f" * 64)),
                      c.HISTORICO_DIVERGENTE)

    def test_entradas_invalidas(self):
        from dataclasses import replace
        local = self.diario.marco()
        for campos in ({"revisao": True}, {"revisao": -1}, {"revisao": 2**63},
                       {"piso": None}, {"caminho": "../x"}, {"sha256_historico": "g" * 64}):
            with self.subTest(campos=campos), self.assertRaises(self.a.ErroAncoraAtualizacao):
                replace(local, **campos)
        for ident in (None, False, "0" * 32, "A" * 32, "a" * 31):
            with self.subTest(ident=ident), self.assertRaises(self.a.ErroAncoraAtualizacao):
                self.a.AncoraObservada(ident, local)
        with self.assertRaises(self.a.ErroAncoraAtualizacao):
            self.a.comparar_ancora(self.inscricao, local, local)

    def test_historico_invalido_nao_emite_marco(self):
        import sqlite3
        from contextlib import closing
        self.preparar()
        with closing(sqlite3.connect(self.arquivo)) as db, db:
            db.execute("UPDATE eventos SET dados=? WHERE revisao=1", ('[7,20,"' + "b"*64 + '"]',))
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^historico_invalido$"):
            self.diario.marco()

    def test_arquivo_ausente_nao_emite_marco(self):
        self.arquivo.unlink()
        with self.assertRaisesRegex(self.d.ErroDiarioAtualizacao, "^ausente$"):
            self.diario.marco()
        self.assertFalse(self.arquivo.exists())


class TravaAutenticidadeTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_trava as t
        self.t = t
        self.sid = "S-1-5-21-1-2-3-1001"

    def test_caminho_windows_estrito(self):
        t = self.t
        self.assertEqual(str(t._caminho(r"C:\Area privada\estado")),
                         r"C:\Area privada\estado")
        for caminho in (r"C:relativo", r"\raiz", r"\\servidor\share\pasta",
                        r"\\?\C:\pasta", r"C:\pasta\..\outra", r"C:\pasta.",
                        r"C:\pasta ", r"C:\pasta:fluxo", r"C:\NUL.txt",
                        r"C:\pasta\\outra", "C:\\", "C:/pasta", None, b"C:\\pasta"):
            with self.subTest(caminho=caminho), self.assertRaises(t.ErroTravaAtualizacao):
                t._caminho(caminho)

    def test_objeto_recusa_alias_tipo_e_conteudo(self):
        t = self.t
        t._validar_objeto(1, 0, 1, 0, diretorio=False)
        t._validar_objeto(1, 0x10, 1, 0, diretorio=True)
        for dados in ((2, 0, 1, 0), (1, 0x400, 1, 0), (1, 0x10, 1, 0),
                      (1, 0, 2, 0), (1, 0, 0, 0), (1, 0, 1, 1)):
            with self.subTest(dados=dados), self.assertRaises(t.ErroTravaAtualizacao):
                t._validar_objeto(*dados, diretorio=False)
        with self.assertRaises(t.ErroTravaAtualizacao):
            t._validar_objeto(1, 0x410, 1, 0, diretorio=True)

    def test_acl_recusa_concessao_dono_e_heranca_inseguros(self):
        t, sid = self.t, self.sid
        aceita = [(0, 3, t._TOTAL, sid), (0, 3, t._TOTAL, t._SISTEMA)]
        t._validar_descritor(sid, True, aceita, sid, diretorio=True)
        t._validar_descritor(sid, False, [(0, 16, t._TOTAL, sid)], sid, diretorio=False)
        for dono, protegido, aces in (
                ("S-1-1-0", True, aceita), (sid, False, aceita), (sid, True, []),
                (sid, True, aceita + [(0, 0, 1, "S-1-1-0")]),
                (sid, True, aceita + [(1, 0, 1, sid)]),
                (sid, True, [(0, 1, t._TOTAL, sid)]),
                (sid, True, [(0, 11, t._TOTAL, sid)]),
                (sid, True, [(0, 3, 1, sid)])):
            with self.subTest(dono=dono, protegido=protegido, aces=aces), \
                    self.assertRaises(t.ErroTravaAtualizacao):
                t._validar_descritor(dono, protegido, aces, sid, diretorio=True)

    @unittest.skipIf(os.name == "nt", "Recusa de plataforma fora do Windows")
    def test_plataforma_sem_fallback(self):
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^plataforma$"):
            with self.t.adquirir(r"C:\pasta"):
                self.fail("nao pode adquirir fora do Windows")


@unittest.skipUnless(os.name == "nt", "Trava nativa exclusiva do Windows")
class TravaAutenticidadeWindowsTest(unittest.TestCase):
    def setUp(self):
        from core import _acl_historico_windows as acl
        from core import atualizacao_trava as t
        self.t = t
        pai = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pasta = pai / "privada"
        acl.criar_privado(self.pasta, acl.operador())
        self.arquivo = self.pasta / "atualizacao.lock"
        self.arquivo.touch(exist_ok=False)

    def filho(self, *, morrer=False):
        import subprocess
        codigo = """
import os, sys
sys.path.insert(0, sys.argv[1])
from core.atualizacao_trava import adquirir, ErroTravaAtualizacao
try:
    with adquirir(sys.argv[2]):
        if sys.argv[3] == '1':
            os._exit(42)
except ErroTravaAtualizacao as erro:
    if str(erro) != 'ocupada':
        raise
    sys.exit(3)
"""
        raiz = str(Path(__file__).resolve().parents[2] / "src")
        return subprocess.run([sys.executable, "-B", "-c", codigo, raiz,
                               str(self.pasta), str(int(morrer))],
                              capture_output=True, text=True, timeout=30)

    def test_exclusao_entre_processos_e_liberacao(self):
        with self.t.adquirir(self.pasta):
            r = self.filho()
            self.assertEqual(r.returncode, 3, r.stderr)
            with self.assertRaises(OSError):
                self.arquivo.rename(self.pasta / "outro.lock")
        r = self.filho()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.arquivo.read_bytes(), b"")

    def test_morte_processo_libera_handle_sem_apagar_arquivo(self):
        r = self.filho(morrer=True)
        self.assertEqual(r.returncode, 42, r.stderr)
        with self.t.adquirir(self.pasta):
            pass
        self.assertTrue(self.arquivo.is_file())

    def test_excecao_libera_handle(self):
        with self.assertRaisesRegex(RuntimeError, "^fixture$"):
            with self.t.adquirir(self.pasta):
                raise RuntimeError("fixture")
        with self.t.adquirir(self.pasta):
            pass

    def test_ausente_nao_cria_e_conteudo_nao_modifica(self):
        self.arquivo.unlink()
        with self.assertRaises(self.t.ErroTravaAtualizacao):
            with self.t.adquirir(self.pasta):
                self.fail("arquivo ausente")
        self.assertFalse(self.arquivo.exists())
        self.arquivo.write_bytes(b"fixture")
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^objeto$"):
            with self.t.adquirir(self.pasta):
                self.fail("arquivo nao vazio")
        self.assertEqual(self.arquivo.read_bytes(), b"fixture")

    def test_hardlink_real_recusado(self):
        alias = self.pasta / "alias.lock"
        os.link(self.arquivo, alias)
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^objeto$"):
            with self.t.adquirir(self.pasta):
                self.fail("hardlink")
        alias.unlink()
        with self.t.adquirir(self.pasta):
            pass

    def test_acl_real_com_concessao_externa_recusada(self):
        import subprocess
        r = subprocess.run(["icacls", str(self.arquivo), "/grant", "*S-1-1-0:(R)"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^acl$"):
            with self.t.adquirir(self.pasta):
                self.fail("DACL ampla")

    def test_junction_real_na_raiz_recusada(self):
        import subprocess
        alias = self.pasta.parent / "junction"
        r = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J",
                            str(alias), str(self.pasta)], capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        try:
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^objeto$"):
                with self.t.adquirir(alias):
                    self.fail("junction")
        finally:
            alias.rmdir()
        self.assertTrue(self.arquivo.is_file())


class CadeiaAutenticidadeTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_trava as t
        self.t = t
        self.sid = "S-1-5-21-1-2-3-1001"
        self.guid = "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\"

    def test_ancestral_permite_leitura_e_criacao_sem_controle(self):
        t = self.t
        t._validar_ancestral(t._TRUSTED_INSTALLER, [(0, 0, 0x1200AF, "S-1-1-0"),
                              (0, 8, t._TOTAL, "S-1-1-0"),
                              (1, 0, 0x40, "S-1-1-0")], self.sid)

    def test_ancestral_recusa_controle_e_dono_nao_confiavel(self):
        t = self.t
        for direito in (0x40, 0x100, 0x10, 0x10000, 0x40000, 0x80000,
                        0x40000000, 0x10000000):
            with self.subTest(direito=direito), self.assertRaisesRegex(t.ErroTravaAtualizacao, "^acl_ancestral$"):
                t._validar_ancestral(self.sid, [(0, 0, direito, "S-1-1-0"),
                                     (1, 0, direito, "S-1-1-0")], self.sid)
        for dono, aces in (("S-1-1-0", [(0, 0, 1, self.sid)]), (self.sid, []),
                           (self.sid, [(5, 0, 1, self.sid)])):
            with self.assertRaisesRegex(t.ErroTravaAtualizacao, "^acl_ancestral$"):
                t._validar_ancestral(dono, aces, self.sid)

    def test_raiz_guid_recusa_subst_e_nomes_alternativos(self):
        self.assertEqual(self.t._raiz_guid(self.guid), self.guid)
        for nome in (self.guid + "pasta", self.guid.rstrip("\\"), "C:\\", "\\\\?\\UNC\\host\\share\\"):
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^raiz_volume$"):
                self.t._raiz_guid(nome)

    def backend(self, *, divergencia=None):
        from contextlib import contextmanager
        from types import SimpleNamespace
        t, guid = self.t, self.guid
        eventos = []

        @contextmanager
        def abrir(nome, *, diretorio, estabilizar=False):
            nome = str(nome)
            eventos.append(("abre", nome, diretorio, estabilizar))
            try:
                yield nome
            finally:
                eventos.append(("fecha", nome))

        def identidade(h, *, diretorio):
            return (8 if divergencia == "volume" and h.endswith("pai") else 7, 1)

        def nome(h):
            if h == "C:\\":
                return guid
            if divergencia == "nome" and h.endswith("pai"):
                return h + "-alias"
            return h

        def acl(h, sid, *, diretorio, ancestral=False):
            eventos.append(("acl", h, ancestral))
            if divergencia == "acl" and h.endswith("pai"):
                raise t.ErroTravaAtualizacao("acl_ancestral")

        win = SimpleNamespace(abrir=abrir, identidade=identidade, nome=nome, validar_acl=acl,
                              _acl=SimpleNamespace(validar_volume=lambda _: None, operador=lambda: self.sid))
        return win, eventos

    def test_cadeia_mantem_handles_ate_final_e_fecha_em_ordem_inversa(self):
        win, eventos = self.backend()
        with patch.object(self.t, "os", type("OS", (), {"name": "nt", "fspath": staticmethod(os.fspath)})()), \
                patch.object(self.t, "_Windows", return_value=win):
            with self.t.adquirir_cadeia("C:\\pai\\privada") as nome:
                self.assertEqual(nome, self.guid + "pai\\privada")
                self.assertFalse(any(e[0] == "fecha" for e in eventos))
                self.assertEqual([e[2] for e in eventos if e[0] == "acl"], [True, True, False, False])
                self.assertEqual([e[3] for e in eventos if e[0] == "abre"], [True, True, True, False])
        abertos = [e[1] for e in eventos if e[0] == "abre"]
        self.assertEqual([e[1] for e in eventos if e[0] == "fecha"], abertos[::-1])

    def test_divergencia_interrompe_cadeia_e_libera_handles(self):
        for divergencia, erro in (("volume", "volume"), ("nome", "nome_final"), ("acl", "acl_ancestral")):
            win, eventos = self.backend(divergencia=divergencia)
            with patch.object(self.t, "os", type("OS", (), {"name": "nt", "fspath": staticmethod(os.fspath)})()), \
                    patch.object(self.t, "_Windows", return_value=win):
                with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^" + erro + "$"):
                    with self.t.adquirir_cadeia("C:\\pai\\privada"):
                        self.fail("cadeia divergente")
            abertos = [e[1] for e in eventos if e[0] == "abre"]
            self.assertEqual(abertos, ["C:\\", self.guid + "pai"])
            self.assertEqual([e[1] for e in eventos if e[0] == "fecha"], abertos[::-1])

    @unittest.skipIf(os.name == "nt", "Recusa de plataforma fora do Windows")
    def test_sem_fallback_fora_do_windows(self):
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^plataforma$"):
            with self.t.adquirir_cadeia("C:\\pai\\privada"):
                self.fail("sem fallback")


@unittest.skipUnless(os.name == "nt", "Cadeia de handles exclusiva do Windows")
class CadeiaAutenticidadeWindowsTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_trava as t
        from core import _acl_historico_windows as acl
        self.t, self.acl = t, acl
        self.sid = acl.operador()
        self.win = t._Windows()
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raiz = pasta / "privada"
        self.pai = self.raiz / "intermediaria"
        self.fim = self.pai / "estado"
        for d in (self.raiz, self.pai, self.fim):
            acl.criar_privado(d, self.sid)

    def filhos(self, pilha, partes):
        h = pilha.enter_context(self.win.abrir(self.raiz, diretorio=True, estabilizar=True))
        volume, _ = self.win.identidade(h, diretorio=True)
        self.win.validar_acl(h, self.sid, diretorio=True)
        nome = self.win.nome(h)
        return self.t._filhos(self.win, pilha, nome, volume, partes, self.sid)

    def test_ancestral_aberto_impede_rename_e_libera_apos_contexto(self):
        from contextlib import ExitStack
        destino = self.raiz / "movida"
        with ExitStack() as pilha:
            nome = self.filhos(pilha, ("intermediaria", "estado"))
            self.assertTrue(nome.endswith("\\intermediaria\\estado"))
            with self.assertRaises(OSError):
                self.pai.rename(destino)
        self.pai.rename(destino)
        self.assertTrue((destino / "estado").is_dir())

    def test_junction_intermediaria_recusada_antes_do_filho(self):
        from contextlib import ExitStack
        import subprocess
        alias = self.raiz / "junction"
        r = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(self.pai)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        try:
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^objeto$"):
                with ExitStack() as pilha:
                    self.filhos(pilha, ("junction", "estado"))
        finally:
            alias.rmdir()
        self.assertTrue(self.fim.is_dir())

    def test_acl_ancestral_real_ampliada_recusada(self):
        from contextlib import ExitStack
        import subprocess
        r = subprocess.run(["icacls", str(self.pai), "/grant", "*S-1-1-0:(M)"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^acl_ancestral$"):
            with ExitStack() as pilha:
                self.filhos(pilha, ("intermediaria", "estado"))

    def test_nome_guid_raiz_real_e_volume(self):
        with self.win.abrir(self.raiz.anchor, diretorio=True, estabilizar=True) as h:
            nome = self.t._raiz_guid(self.win.nome(h))
            self.acl.validar_volume(nome)
            volume, _ = self.win.identidade(h, diretorio=True)
            with self.win.abrir(nome, diretorio=True, estabilizar=True) as outro:
                self.assertEqual(self.win.identidade(outro, diretorio=True)[0], volume)
                self.assertEqual(self.win.nome(outro), nome)


class ArmazenamentoAutenticidadeTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_armazenamento as a
        from core import atualizacao_trava as t
        self.a, self.t = a, t
        self.nome = "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\privada"
        self.sid = "S-1-5-21-1-2-3-1001"
        self.identidade = a.IdentidadeArmazenamento(self.nome, self.sid, 7, 11, 12, 13)

    def test_identidade_exige_tipos_e_objetos_distintos(self):
        from dataclasses import replace
        for campos in ({"volume": True}, {"volume": 2**32}, {"diretorio": 0},
                       {"trava": 11}, {"diario": 2**64}, {"sid": ""},
                       {"nome": "C:\\privada"}, {"nome": self.nome + "\\..\\outra"}):
            with self.subTest(campos=campos), self.assertRaises(self.t.ErroTravaAtualizacao):
                replace(self.identidade, **campos)

    def test_uri_guid_preserva_nome_literal_e_modo_rw(self):
        from pathlib import PureWindowsPath
        from urllib.parse import unquote
        diario = object.__new__(self.a._DiarioGUID)
        diario._arquivo = PureWindowsPath(self.nome + "\\estado-atualizacao.sqlite3")
        uri = diario._uri()
        self.assertTrue(uri.startswith("file:%5C%5C%3F%5C"))
        self.assertEqual(uri.count("?"), 1)
        nome, parametros = uri[5:].split("?")
        self.assertEqual(unquote(nome), str(diario._arquivo))
        self.assertEqual(parametros, "mode=rw")

    def test_auxiliares_ou_falha_de_inspecao_recusados(self):
        win = Mock()
        arquivo = self.nome + "\\estado-atualizacao.sqlite3"
        win.ausente.return_value = True
        self.a._sem_auxiliares(win, arquivo)
        self.assertEqual([c.args[0] for c in win.ausente.call_args_list],
                         [arquivo + s for s in ("-journal", "-wal", "-shm")])
        for sufixo in ("-journal", "-wal", "-shm"):
            win.ausente.side_effect = lambda n: not n.endswith(sufixo)
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^auxiliar_existente$"):
                self.a._sem_auxiliares(win, arquivo)
        win.ausente.side_effect = self.t.ErroTravaAtualizacao("atributos")
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^atributos$"):
            self.a._sem_auxiliares(win, arquivo)

    def test_identidade_divergente_nao_abre_sqlite(self):
        from contextlib import contextmanager
        from dataclasses import replace
        identidade = self.identidade

        @contextmanager
        def objetos(*_):
            yield identidade, Mock()

        with patch.object(self.a, "_objetos", objetos), patch.object(self.a, "_DiarioGUID") as diario:
            for campos in ({"diretorio": 21}, {"trava": 22}, {"diario": 23},
                           {"volume": 8}, {"sid": self.sid + "2"},
                           {"nome": self.nome + "2"}):
                with self.subTest(campos=campos), self.assertRaisesRegex(
                        self.t.ErroTravaAtualizacao, "^vinculo_armazenamento$"):
                    with self.a._sessao_objetos((), replace(identidade, **campos), None, None):
                        self.fail("vinculo divergente")
            diario.assert_not_called()

    def test_sessao_verifica_antes_depois_e_invalida_em_falha(self):
        eventos = []
        diario = Mock()
        diario.ler.side_effect = lambda: eventos.append("ler") or 1
        conferir = Mock(side_effect=lambda: eventos.append("conferir"))
        s = self.a._SessaoDiario(diario, conferir)
        self.assertEqual(s.ler(), 1)
        self.assertEqual(eventos, ["conferir", "ler", "conferir"])
        conferir.side_effect = [None, self.t.ErroTravaAtualizacao("auxiliar_existente")]
        diario.preparar.return_value = "commit"
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^auxiliar_existente$"):
            s.preparar(None, None)
        diario.preparar.assert_called_once()
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^sessao$"):
            s.ler()
        diario.ler.assert_called_once()

    def test_sessao_nao_escapa_contexto_nem_aceita_outra_thread(self):
        from contextlib import contextmanager
        identidade = self.identidade

        @contextmanager
        def objetos(*_):
            yield identidade, Mock()

        with patch.object(self.a, "_objetos", objetos), patch.object(self.a, "_DiarioGUID") as diario:
            with self.a._sessao_objetos((), identidade, None, None) as s:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^sessao$"):
                        pool.submit(s.ler).result()
                self.assertFalse(hasattr(s, "inicializar"))
                s.ler()
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^sessao$"):
                s.ler()
            diario.return_value.ler.assert_called_once()


    def test_fluxo_publico_exige_inscricao_e_mantem_contextos(self):
        from contextlib import contextmanager
        eventos = []
        identidade = self.identidade

        @contextmanager
        def cadeia(pasta):
            eventos.append("cadeia")
            try:
                yield (pasta,)
            finally:
                eventos.append("fecha_cadeia")

        @contextmanager
        def objetos(*_):
            eventos.append("objetos")
            try:
                yield identidade, Mock()
            finally:
                eventos.append("fecha_objetos")

        with patch.object(self.t, "_cadeia", cadeia), patch.object(self.a, "_objetos", objetos), \
                patch.object(self.a, "_DiarioGUID") as diario:
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^vinculo_armazenamento$"):
                with self.a.abrir_diario(None, None, None, None):
                    self.fail("sem inscricao")
            self.assertEqual(eventos, [])
            self.assertEqual(self.a.observar_identidade("pasta"), identidade)
            diario.assert_not_called()
            self.assertEqual(eventos, ["cadeia", "objetos", "fecha_objetos", "fecha_cadeia"])
            eventos.clear()
            with self.a.abrir_diario("pasta", identidade, None, None) as s:
                s.ler()
                self.assertEqual(eventos, ["cadeia", "objetos"])
            self.assertEqual(eventos, ["cadeia", "objetos", "fecha_objetos", "fecha_cadeia"])


@unittest.skipUnless(os.name == "nt", "Armazenamento protegido exclusivo do Windows")
class ArmazenamentoAutenticidadeWindowsTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_armazenamento as a
        from core import atualizacao_trava as t
        from core import _acl_historico_windows as acl
        from core import atualizacao_autenticidade as c
        from core import atualizacao_transacao as m
        from core import atualizacao_diario as d
        self.a, self.t, self.c, self.m, self.d = a, t, c, m, d
        self.win = t._Windows()
        self.sid = acl.operador()
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory())) / "privada"
        acl.criar_privado(self.pasta, self.sid)
        self.lock = self.pasta / "atualizacao.lock"
        self.lock.touch(exist_ok=False)
        self.arquivo = self.pasta / "estado-atualizacao.sqlite3"
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.caminho = "estavel/windows/amd64/equipalvo.exe"
        self.anterior = m.IdentidadeBytes(10, "a" * 64)
        self.estado = m.EstadoTransacao(c.PisoAtualizacao(self.escopo, 7), self.caminho,
                                       self.anterior)
        self.alvo = c.AlvoCandidato(self.escopo, self.caminho, 8, 20, "b" * 64)
        self.diario = d.DiarioAtualizacao(self.pasta, self.escopo, self.caminho)
        self.inicial = self.diario.inicializar(self.estado)

    def cadeia(self, pilha):
        w = self.win
        h = pilha.enter_context(w.abrir(self.pasta, diretorio=True, estabilizar=True))
        v, i = w.identidade(h, diretorio=True)
        w.validar_acl(h, self.sid, diretorio=True)
        nome = w.nome(h)
        l = pilha.enter_context(w.abrir(nome + "\\atualizacao.lock", diretorio=False))
        vl, il = w.identidade(l, diretorio=False)
        self.assertEqual(vl, v)
        w.validar_acl(l, self.sid, diretorio=False)
        return w, nome, self.sid, v, i, il

    def test_sqlite_real_por_guid_com_handle_retido_e_journal_legitimo(self):
        from contextlib import ExitStack
        with ExitStack() as pilha:
            cadeia = self.cadeia(pilha)
            with self.a._objetos(*cadeia) as (identidade, _):
                pass
            with self.a._sessao_objetos(cadeia, identidade, self.escopo, self.caminho) as s:
                self.assertEqual(s.ler(), self.inicial)
                self.assertEqual(s.marco().revisao, 0)
                with self.assertRaises(OSError):
                    self.arquivo.rename(self.pasta / "movido.sqlite3")
                p = s.preparar(self.inicial, self.alvo)
                o = self.m.ObservacaoArquivos(self.anterior, None, None)
                f = s.encerrar(p, p.estado.pendente, o, confirmar_candidato=False)
                self.assertEqual(f.estado.piso.sequencia, 8)
                self.assertEqual(s.marco().revisao, 2)
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^sessao$"):
                s.ler()
        self.assertEqual(self.diario.ler(), f)
        self.assertFalse(self.arquivo.with_name(self.arquivo.name + "-journal").exists())

    def test_hardlink_e_journal_residual_recusados_sem_modificacao(self):
        from contextlib import ExitStack
        alias = self.pasta / "alias.sqlite3"
        os.link(self.arquivo, alias)
        with ExitStack() as pilha, self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^objeto$"):
            with self.a._objetos(*self.cadeia(pilha)):
                self.fail("hardlink")
        alias.unlink()
        for sufixo in ("-journal", "-wal", "-shm"):
            auxiliar = self.arquivo.with_name(self.arquivo.name + sufixo)
            auxiliar.write_bytes(b"fixture")
            with ExitStack() as pilha, self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^auxiliar_existente$"):
                with self.a._objetos(*self.cadeia(pilha)):
                    self.fail("auxiliar residual")
            self.assertEqual(auxiliar.read_bytes(), b"fixture")
            auxiliar.unlink()
        self.assertEqual(self.diario.ler(), self.inicial)

    def test_banco_substituido_por_copia_identica_recusado(self):
        from contextlib import ExitStack
        with ExitStack() as pilha, self.a._objetos(*self.cadeia(pilha)) as (identidade, _):
            pass
        # Manter original vivo, garantindo file ID distinto da copia.
        original = self.pasta / "original.sqlite3"
        self.arquivo.rename(original)
        self.arquivo.write_bytes(original.read_bytes())
        with ExitStack() as pilha, self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^vinculo_armazenamento$"):
            with self.a._sessao_objetos(self.cadeia(pilha), identidade, self.escopo, self.caminho):
                self.fail("banco substituido")
        self.assertEqual(self.diario.ler(), self.inicial)

    def test_acl_real_ampliada_no_diario_recusada(self):
        from contextlib import ExitStack
        import subprocess
        r = subprocess.run(["icacls", str(self.arquivo), "/grant", "*S-1-1-0:(R)"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        with ExitStack() as pilha, self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^acl$"):
            with self.a._objetos(*self.cadeia(pilha)):
                self.fail("DACL ampla")

    def test_diario_ausente_nao_criado(self):
        from contextlib import ExitStack
        self.arquivo.unlink()
        with ExitStack() as pilha, self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^abertura$"):
            with self.a._objetos(*self.cadeia(pilha)):
                self.fail("diario ausente")
        self.assertFalse(self.arquivo.exists())


class RecuperacaoDiarioAutenticidadeTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_recuperacao_diario as r
        from core import atualizacao_ancora as a
        from core import atualizacao_armazenamento as ar
        from core import atualizacao_autenticidade as c
        self.r, self.a, self.c = r, a, c
        self.inscricao = "1" * 32
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.caminho = "estavel/windows/amd64/equipalvo.exe"
        self.identidade = ar.IdentidadeArmazenamento(
            "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\privada",
            "S-1-5-21-1-2-3-1001", 7, 11, 12, 13)
        self.marco = a.MarcoDiario(2, c.PisoAtualizacao(self.escopo, 8), self.caminho, "a" * 64)
        self.ancora = a.AncoraObservada(self.inscricao, self.marco)

    def avaliar(self, **alteracoes):
        argumentos = dict(inscricao=self.inscricao, identidade_esperada=self.identidade,
                          identidade_antes=self.identidade, identidade_depois=self.identidade,
                          ancora_antes=self.ancora, ancora_depois=self.ancora,
                          recuperado=self.marco)
        argumentos.update(alteracoes)
        return self.r.avaliar_recuperacao(**argumentos)

    def test_concordancia_exata_e_sem_marco(self):
        self.assertIs(self.avaliar(), self.r.ResultadoRecuperacaoDiario.COINCIDENTE)
        self.assertIs(self.avaliar(recuperado=None), self.r.ResultadoRecuperacaoDiario.SEM_MARCO)

    def test_identidade_ausente_ou_alterada_em_qualquer_extremo(self):
        from dataclasses import replace
        for campo in ("identidade_antes", "identidade_depois"):
            for valor in (None, replace(self.identidade, diario=14)):
                with self.subTest(campo=campo, valor=valor):
                    self.assertIs(self.avaliar(**{campo: valor}),
                                  self.r.ResultadoRecuperacaoDiario.VINCULO_DIVERGENTE)

    def test_ancora_indisponivel_ou_inscricao_errada(self):
        from dataclasses import replace
        for campo in ("ancora_antes", "ancora_depois"):
            self.assertIs(self.avaliar(**{campo: None}),
                          self.r.ResultadoRecuperacaoDiario.ANCORA_INDISPONIVEL)
            self.assertIs(self.avaliar(**{campo: replace(self.ancora, inscricao="2" * 32)}),
                          self.r.ResultadoRecuperacaoDiario.VINCULO_DIVERGENTE)

    def test_ancora_muda_durante_ensaio_mesmo_se_resultado_coincide(self):
        from dataclasses import replace
        novo = replace(self.marco, revisao=3, sha256_historico="b" * 64)
        self.assertIs(self.avaliar(ancora_depois=replace(self.ancora, marco=novo), recuperado=novo),
                      self.r.ResultadoRecuperacaoDiario.ANCORA_ALTERADA)

    def test_revisao_piso_digest_e_escopo_divergentes(self):
        from dataclasses import replace
        r = self.r.ResultadoRecuperacaoDiario
        casos = ((replace(self.marco, revisao=1), r.LOCAL_ANTERIOR),
                 (replace(self.marco, revisao=3), r.LOCAL_ADIANTADO),
                 (replace(self.marco, piso=self.c.PisoAtualizacao(self.escopo, 7)), r.HISTORICO_DIVERGENTE),
                 (replace(self.marco, sha256_historico="b" * 64), r.HISTORICO_DIVERGENTE),
                 (replace(self.marco, caminho="outro.exe"), r.VINCULO_DIVERGENTE))
        for marco, esperado in casos:
            with self.subTest(marco=marco):
                self.assertIs(self.avaliar(recuperado=marco), esperado)

    def test_tipos_invalidos_nao_sao_evidencia(self):
        for campos in ({"inscricao": "0" * 32}, {"identidade_esperada": None},
                       {"identidade_antes": {}}, {"identidade_depois": False},
                       {"ancora_antes": self.marco}, {"ancora_depois": {}},
                       {"recuperado": True}):
            with self.subTest(campos=campos), self.assertRaisesRegex(ValueError, "^evidencia_recuperacao$"):
                self.avaliar(**campos)

    def test_hot_journal_real_recuperado_em_copia_preserva_piso_e_original(self):
        import shutil
        import subprocess
        from dataclasses import replace
        from core import atualizacao_diario as d
        from core import atualizacao_transacao as t
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        origem, copia = pasta / "origem", pasta / "copia"
        origem.mkdir()
        copia.mkdir()
        diario = d.DiarioAtualizacao(origem, self.escopo, self.caminho)
        anterior = t.IdentidadeBytes(10, "a" * 64)
        estado = t.EstadoTransacao(self.c.PisoAtualizacao(self.escopo, 7), self.caminho, anterior)
        leitura = diario.inicializar(estado)
        observacao = t.ObservacaoArquivos(anterior, None, None)
        for seq in range(8, 72):
            alvo = self.c.AlvoCandidato(self.escopo, self.caminho, seq, 20, "b" * 64)
            p = diario.preparar(leitura, alvo)
            leitura = diario.encerrar(p, p.estado.pendente, observacao, confirmar_candidato=False)
        # Preservar inclusive uma transacao de instalacao pendente no marco duravel.
        alvo = self.c.AlvoCandidato(self.escopo, self.caminho, 72, 20, "b" * 64)
        leitura = diario.preparar(leitura, alvo)
        marco = diario.marco()
        arquivo = origem / "estado-atualizacao.sqlite3"
        journal = origem / (arquivo.name + "-journal")
        antes = arquivo.read_bytes()
        codigo = """
import os, sqlite3, sys
con = sqlite3.connect(sys.argv[1], isolation_level=None)
con.execute('PRAGMA synchronous=EXTRA')
con.execute('PRAGMA cache_size=1')
con.execute('PRAGMA cache_spill=ON')
con.execute('BEGIN IMMEDIATE')
con.execute("UPDATE eventos SET dados='fixture interrompida'")
os._exit(42)
"""
        filho = subprocess.run([sys.executable, "-B", "-c", codigo, str(arquivo)],
                               capture_output=True, text=True, timeout=30)
        self.assertEqual(filho.returncode, 42, filho.stderr)
        dados, residuo = arquivo.read_bytes(), journal.read_bytes()
        self.assertNotEqual(dados, antes)  # houve escrita no banco antes do commit
        self.assertGreater(len(residuo), 512)
        self.assertEqual(residuo[:8], bytes.fromhex("d9d505f920a163d7"))
        shutil.copyfile(arquivo, copia / arquivo.name)
        shutil.copyfile(journal, copia / journal.name)
        ensaio = d.DiarioAtualizacao(copia, self.escopo, self.caminho)
        recuperado = ensaio.marco()  # SQLite recupera apenas a fixture copiada
        self.assertEqual(ensaio.ler(), leitura)
        self.assertEqual(recuperado, marco)
        self.assertEqual(recuperado.piso.sequencia, 72)
        self.assertIsNotNone(leitura.estado.pendente)
        self.assertFalse((copia / journal.name).exists())
        self.assertEqual(arquivo.read_bytes(), dados)
        self.assertEqual(journal.read_bytes(), residuo)
        ancora = self.a.AncoraObservada(self.inscricao, marco)
        self.assertIs(self.avaliar(ancora_antes=ancora, ancora_depois=ancora, recuperado=recuperado),
                      self.r.ResultadoRecuperacaoDiario.COINCIDENTE)
        superior = replace(ancora, marco=replace(marco, revisao=marco.revisao + 1,
                                                 piso=self.c.PisoAtualizacao(self.escopo, 73)))
        self.assertIs(self.avaliar(ancora_antes=superior, ancora_depois=superior, recuperado=recuperado),
                      self.r.ResultadoRecuperacaoDiario.LOCAL_ANTERIOR)


class CapturaDiarioTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_captura as c
        from core import atualizacao_armazenamento as a
        self.c = c
        self.t = c.trava
        self.nome = "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\privada"
        self.sid = "S-1-5-21-1-2-3-1001"
        self.identidade = a.IdentidadeArmazenamento(self.nome, self.sid, 7, 11, 12, 13)
        self.banco = b"SQLite format 3\x00" + b"\x02\x00\x01\x01" + bytes(492)
        self.journal = c._MAGIC + bytes(12) + (512).to_bytes(4, "big") * 2 + bytes(512 - 28 + 520)

    def test_filtro_superficial_recusa_cabecalhos_e_super_journal(self):
        self.c._inspecionar(self.banco, self.journal)
        for banco in (b"", self.banco[:-1], self.banco[:18] + b"\x02\x02" + self.banco[20:],
                      self.banco[:16] + b"\x00\x03" + self.banco[18:]):
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^cabecalho_banco$"):
                self.c._inspecionar(banco, self.journal)
        for journal in (b"", bytes(len(self.journal)), self.journal[:28],
                        self.journal[:20] + bytes(4) + self.journal[24:],
                        self.journal[:24] + (4096).to_bytes(4, "big") + self.journal[28:],
                        self.journal + self.c._MAGIC):
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^cabecalho_journal$"):
                self.c._inspecionar(self.banco, journal)

    def backend(self, falha=None):
        from contextlib import contextmanager
        from types import SimpleNamespace
        eventos, ativos = [], set()
        arquivo = self.nome + "\\estado-atualizacao.sqlite3"
        residuo = arquivo + "-journal"

        @contextmanager
        def abrir(nome, *, diretorio):
            self.assertFalse(diretorio)
            ativos.add(nome)
            eventos.append(("abre", nome))
            try:
                yield nome
            finally:
                ativos.remove(nome)
                eventos.append(("fecha", nome))

        def identidade(h, *, diretorio, vazio):
            self.assertFalse(diretorio or vazio)
            return (8 if falha == "volume" else 7, 13 if h == arquivo else 14)

        def ler(h, limite):
            self.assertEqual(ativos, {arquivo, residuo})
            self.assertEqual(limite, self.c._LIMITE)
            eventos.append(("le", h))
            if falha == "leitura" and h == residuo:
                raise self.t.ErroTravaAtualizacao("leitura")
            return self.banco if h == arquivo else self.journal

        def acl(h, sid, *, diretorio):
            self.assertEqual(sid, self.sid)
            if falha == "acl" and h == residuo:
                raise self.t.ErroTravaAtualizacao("acl")

        def ausente(n):
            return falha != "wal" and not (falha == "wal_depois" and any(e[0] == "le" for e in eventos))

        win = SimpleNamespace(abrir=abrir, identidade=identidade, nome=lambda h: h,
                              validar_acl=acl, ler_limitado=ler, ausente=ausente)
        return (win, self.nome, self.sid, 7, 11, 12), eventos, ativos

    def test_captura_le_ambos_handles_e_calcula_hashes(self):
        cadeia, eventos, ativos = self.backend()
        resultado = self.c._capturar(cadeia, self.identidade)
        self.assertEqual(resultado.identidade, self.identidade)
        self.assertEqual(resultado.id_journal, 14)
        self.assertEqual(resultado.banco, self.banco)
        self.assertEqual(resultado.journal, self.journal)
        self.assertEqual(resultado.sha256_banco, sha256(self.banco).hexdigest())
        self.assertEqual(resultado.sha256_journal, sha256(self.journal).hexdigest())
        self.assertNotIn(repr(self.banco), repr(resultado))
        self.assertFalse(ativos)
        self.assertEqual([e[0] for e in eventos], ["abre", "abre", "le", "le", "fecha", "fecha"])

    def test_vinculo_divergente_recusado_antes_de_ler(self):
        from dataclasses import replace
        cadeia, eventos, ativos = self.backend()
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^vinculo_armazenamento$"):
            self.c._capturar(cadeia, replace(self.identidade, diario=99))
        self.assertFalse(ativos)
        self.assertFalse(any(e[0] == "le" for e in eventos))

    def test_falhas_nao_retornam_captura_e_liberam_handles(self):
        for falha, erro in (("volume", "identidade_captura"), ("acl", "acl"), ("leitura", "leitura"),
                            ("wal", "auxiliar_existente"), ("wal_depois", "auxiliar_existente")):
            cadeia, eventos, ativos = self.backend(falha)
            with self.subTest(falha=falha), self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^" + erro + "$"):
                self.c._capturar(cadeia, self.identidade)
            self.assertFalse(ativos)

    def test_api_publica_requer_inscricao_e_retencao_da_cadeia(self):
        from contextlib import contextmanager
        eventos = []
        cadeia, _, _ = self.backend()

        @contextmanager
        def abrir(pasta):
            eventos.append("abre")
            try:
                yield cadeia
            finally:
                eventos.append("fecha")

        with patch.object(self.t, "_cadeia", abrir):
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^vinculo_armazenamento$"):
                self.c.capturar(None, None)
            self.assertEqual(eventos, [])
            self.assertEqual(self.c.capturar("pasta", self.identidade).banco, self.banco)
            self.assertEqual(eventos, ["abre", "fecha"])


@unittest.skipUnless(os.name == "nt", "Captura por handles exclusiva do Windows")
class CapturaDiarioWindowsTest(unittest.TestCase):
    setUp = ArmazenamentoAutenticidadeWindowsTest.setUp
    cadeia = ArmazenamentoAutenticidadeWindowsTest.cadeia

    def preparar_residuo(self):
        from contextlib import ExitStack
        from core import atualizacao_captura as c
        with ExitStack() as pilha, self.a._objetos(*self.cadeia(pilha)) as (identidade, _):
            pass
        banco = self.arquivo.read_bytes()
        pagina = int.from_bytes(banco[16:18], "big")
        pagina = 65536 if pagina == 1 else pagina
        # Envelope sintetico: nao e prova de hot journal nem sera aberto pelo SQLite.
        residuo = c._MAGIC + bytes(12) + (512).to_bytes(4, "big") + pagina.to_bytes(4, "big")
        residuo += bytes(512 - 28 + pagina + 8)
        journal = self.arquivo.with_name(self.arquivo.name + "-journal")
        journal.write_bytes(residuo)
        return c, identidade, journal, banco, residuo

    def test_captura_real_por_handle_preserva_bytes_e_journal(self):
        from contextlib import ExitStack
        c, identidade, journal, banco, residuo = self.preparar_residuo()
        with ExitStack() as pilha:
            resultado = c._capturar(self.cadeia(pilha), identidade)
        self.assertEqual(resultado.banco, banco)
        self.assertEqual(resultado.journal, residuo)
        self.assertEqual(resultado.sha256_journal, sha256(residuo).hexdigest())
        self.assertEqual(self.arquivo.read_bytes(), banco)
        self.assertEqual(journal.read_bytes(), residuo)

    def test_handle_de_escrita_existente_e_limite_recusados(self):
        from contextlib import ExitStack
        c, identidade, journal, banco, residuo = self.preparar_residuo()
        with self.arquivo.open("rb+"), ExitStack() as pilha:
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^ocupada$"):
                c._capturar(self.cadeia(pilha), identidade)
        with self.win.abrir(self.arquivo, diretorio=False) as h:
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^limite_captura$"):
                self.win.ler_limitado(h, 1)
        self.assertEqual(self.arquivo.read_bytes(), banco)
        self.assertEqual(journal.read_bytes(), residuo)

    def test_hardlink_journal_recusado(self):
        from contextlib import ExitStack
        c, identidade, journal, banco, residuo = self.preparar_residuo()
        os.link(journal, self.pasta / "alias-journal")
        with ExitStack() as pilha, self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^objeto$"):
            c._capturar(self.cadeia(pilha), identidade)
        self.assertEqual(journal.read_bytes(), residuo)


class JournalEstruturalTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_journal as j
        self.j = j
        self.mag = bytes.fromhex("d9d505f920a163d7")

    @staticmethod
    def banco(pagina=512, paginas=4):
        tamanho = 1 if pagina == 65536 else pagina
        return (b"SQLite format 3\x00" + tamanho.to_bytes(2, "big") + b"\x01\x01"
                + bytes(pagina * paginas - 20))

    def segmento(self, numeros, *, pagina=512, setor=512, originais=4, nonce=0xFFFFFFFE):
        import struct
        dados = bytes([3]) * pagina
        # Vetor independente: para pagina 512, amostras 312 e 112 => soma 6.
        soma = (nonce + 3 * ((pagina - 1) // 200)) % 2**32
        h = self.mag + struct.pack(">5I", len(numeros), nonce, originais, setor, pagina)
        return h + bytes(setor - 28) + b"".join(
            struct.pack(">I", i) + dados + struct.pack(">I", soma) for i in numeros)

    @staticmethod
    def alinhar(dados, setor=512):
        return dados + bytes((-len(dados)) % setor)

    def recusar(self, banco, journal, codigo):
        with self.assertRaisesRegex(self.j.ErroJournal, "^" + codigo + "$"):
            self.j.analisar(banco, journal)

    def test_segmentos_finitos_checksums_e_hashes(self):
        banco = self.banco()
        journal = self.alinhar(self.segmento([1, 2])) + self.segmento([4], nonce=7)
        r = self.j.analisar(banco, journal)
        self.assertEqual((r.pagina, r.setor, r.paginas_originais, r.segmentos, r.registros),
                         (512, 512, 4, 2, 3))
        self.assertEqual(r.sha256_banco, sha256(banco).hexdigest())
        self.assertEqual(r.sha256_journal, sha256(journal).hexdigest())
        self.assertEqual(self.segmento([1])[-4:], b"\x00\x00\x00\x04")
        self.assertEqual(self.j.analisar(self.banco(65536), self.segmento([1], pagina=65536)).pagina,
                         65536)

    def test_tipos_limites_e_cabecalho_do_banco(self):
        banco, journal = self.banco(), self.segmento([1])
        for b, j in ((bytearray(banco), journal), (banco, memoryview(journal)),
                     (b"", journal), (banco, b""), (banco, bytes(self.j._LIMITE + 1))):
            self.recusar(b, j, "entrada")
        for b in (banco[:-1], bytes(len(banco)), banco[:18] + b"\x02\x02" + banco[20:],
                  banco[:16] + b"\x00\x03" + banco[18:]):
            self.recusar(b, journal, "banco")

    def test_contagens_dimensoes_e_cabecalhos_inconsistentes(self):
        banco, journal = self.banco(), self.segmento([1])
        for offset, valor in ((8, 0), (8, 0xFFFFFFFF), (8, 5), (16, 0), (16, 0xFFFFFFFF),
                              (20, 0), (20, 513), (24, 4096)):
            self.recusar(banco, journal[:offset] + valor.to_bytes(4, "big") + journal[offset + 4:],
                         "cabecalho")
        self.recusar(banco, self.alinhar(journal) + self.segmento([2], originais=5), "cabecalho")
        self.recusar(banco, self.alinhar(journal) + self.segmento([2], setor=1024), "cabecalho")
        self.recusar(banco, bytes(len(journal)), "cabecalho")

    def test_paginas_fora_do_limite_ou_repetidas(self):
        banco = self.banco()
        for numeros in ([0], [5], [1, 1], [0xFFFFFFFF]):
            self.recusar(banco, self.segmento(numeros), "pagina")
        self.recusar(banco, self.alinhar(self.segmento([1])) + self.segmento([1]), "pagina")

    def test_checksum_parcial_nao_e_autenticidade(self):
        banco, journal = self.banco(), self.segmento([1])
        alterado = bytearray(journal)
        alterado[512 + 4 + 312] ^= 1  # byte amostrado
        self.recusar(banco, bytes(alterado), "checksum")
        alterado = bytearray(journal)
        alterado[-1] ^= 1
        self.recusar(banco, bytes(alterado), "checksum")
        alterado = bytearray(journal)
        alterado[512 + 4 + 1] ^= 1  # fora da amostra: checksum nao detecta
        r = self.j.analisar(banco, bytes(alterado))
        self.assertNotEqual(r.sha256_journal, self.j.analisar(banco, journal).sha256_journal)

    def test_truncamentos_padding_caudas_e_trailer(self):
        banco, journal = self.banco(), self.segmento([1])
        self.recusar(banco, journal[:27], "cabecalho")
        self.recusar(banco, journal[:-1], "truncado")
        self.recusar(banco, journal[:28] + b"\x01" + journal[29:], "padding")
        self.recusar(banco, journal + b"\x01" + bytes(503) + self.segmento([2]), "padding")
        self.recusar(banco, journal + b"\x00", "cauda")
        self.recusar(banco, self.alinhar(journal) + bytes(512), "cauda")
        self.recusar(banco, journal + b"fixture-mj" + self.mag, "trailer")

    def test_journal_real_de_crash_e_prefixo_sincronizado(self):
        import sqlite3
        import struct
        import subprocess
        from contextlib import closing
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        arquivo = pasta / "fixture.sqlite3"
        with closing(sqlite3.connect(arquivo)) as db:
            db.execute("PRAGMA page_size=4096")
            db.execute("CREATE TABLE fixture (dados BLOB)")
            db.executemany("INSERT INTO fixture VALUES (?)", [(b"a" * 3000,)] * 64)
            db.commit()
        antes = arquivo.read_bytes()
        codigo = """
import os, sqlite3, sys
con = sqlite3.connect(sys.argv[1], isolation_level=None)
con.execute('PRAGMA synchronous=EXTRA')
con.execute('PRAGMA cache_size=1')
con.execute('PRAGMA cache_spill=ON')
con.execute('BEGIN IMMEDIATE')
con.execute('UPDATE fixture SET dados=zeroblob(3000)')
os._exit(42)
"""
        filho = subprocess.run([sys.executable, "-B", "-c", codigo, str(arquivo)],
                               capture_output=True, text=True, timeout=30)
        self.assertEqual(filho.returncode, 42, filho.stderr)
        residuo = arquivo.with_name(arquivo.name + "-journal")
        banco, journal = arquivo.read_bytes(), residuo.read_bytes()
        self.assertNotEqual(banco, antes)
        # Selecionar para o teste um prefixo de segmentos declarados completos.
        # Nunca modificar o arquivo ou usar o prefixo para recuperar SQLite.
        pos = fim = segmentos = registros = 0
        while journal[pos:pos + 8] == self.mag:
            n, _, orig, setor, pagina = struct.unpack_from(">5I", journal, pos + 8)
            self.assertTrue(0 < n <= orig)
            fim = pos + setor + n * (pagina + 8)
            self.assertLessEqual(fim, len(journal))
            segmentos += 1
            registros += n
            pos = (fim + setor - 1) // setor * setor
        self.assertGreater(segmentos, 0)
        r = self.j.analisar(banco, journal[:fim])
        self.assertEqual((r.segmentos, r.registros), (segmentos, registros))
        if fim != len(journal):
            with self.assertRaises(self.j.ErroJournal):
                self.j.analisar(banco, journal)
        else:
            self.assertEqual(self.j.analisar(banco, journal), r)
        self.assertEqual(arquivo.read_bytes(), banco)
        self.assertEqual(residuo.read_bytes(), journal)


class EvidenciaRecuperacaoTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_recuperacao_diario as r
        from core import atualizacao_ancora as a
        from core import atualizacao_armazenamento as ar
        from core import atualizacao_autenticidade as c
        from core import atualizacao_captura as cap
        from struct import pack
        self.r, self.a, self.c, self.cap = r, a, c, cap
        self.inscricao = "1" * 32
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.caminho = "estavel/windows/amd64/equipalvo.exe"
        self.identidade = ar.IdentidadeArmazenamento(
            "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\privada",
            "S-1-5-21-1-2-3-1001", 7, 11, 12, 13)
        banco = b"SQLite format 3\x00" + b"\x02\x00\x01\x01" + bytes(492)
        journal = bytes.fromhex("d9d505f920a163d7") + pack(">5I", 1, 5, 1, 512, 512)
        journal += bytes(484) + pack(">I", 1) + bytes(512) + pack(">I", 5)
        self.captura = cap.CapturaDiario(self.identidade, 14, banco, journal)
        self.evidencia = self.vincular()
        self.marco = a.MarcoDiario(2, c.PisoAtualizacao(self.escopo, 8), self.caminho, "a" * 64)
        self.ancora = a.AncoraObservada(self.inscricao, self.marco)
        self.recuperado = r.MarcoRecuperadoVinculado(self.evidencia.sha256_evidencia, self.marco)

    def argumentos(self):
        return dict(inscricao=self.inscricao, identidade_esperada=self.identidade,
                    escopo=self.escopo, caminho=self.caminho, captura=self.captura)

    def vincular(self, **alteracoes):
        args = self.argumentos()
        args.update(alteracoes)
        return self.r.vincular_captura(**args)

    def avaliar(self, **alteracoes):
        args = self.argumentos()
        args.update(sha256_esperado=self.evidencia.sha256_evidencia,
                    identidade_depois=self.identidade, ancora_antes=self.ancora,
                    ancora_depois=self.ancora, recuperado=self.recuperado)
        args.update(alteracoes)
        return self.r.avaliar_evidencias(**args)

    def test_vetor_canonico_e_concordancia(self):
        self.assertEqual(self.vincular(), self.evidencia)
        self.assertEqual(self.evidencia.sha256_evidencia,
                         "09eeef679f40cf023a0b158788748466c17f2729c1b731de8d6ee3802550d27a")
        self.assertEqual(self.evidencia.estrutura.sha256_banco, self.captura.sha256_banco)
        self.assertEqual(self.evidencia.estrutura.sha256_journal, self.captura.sha256_journal)
        self.assertIs(self.avaliar(), self.r.ResultadoRecuperacaoDiario.COINCIDENTE)

    def test_troca_de_bytes_validos_ou_id_journal(self):
        from dataclasses import replace
        banco = self.captura.banco[:-1] + b"\x01"
        journal = bytearray(self.captura.journal)
        journal[517] ^= 1  # byte fora da amostra do checksum SQLite
        for outra in (replace(self.captura, banco=banco),
                      replace(self.captura, journal=bytes(journal)),
                      replace(self.captura, id_journal=15)):
            with self.subTest(outra=outra):
                nova = self.vincular(captura=outra)
                self.assertNotEqual(nova.sha256_evidencia, self.evidencia.sha256_evidencia)
                self.assertIs(self.avaliar(captura=outra), self.r.ResultadoRecuperacaoDiario.VINCULO_DIVERGENTE)
                self.assertIs(self.avaliar(captura=outra, sha256_esperado=nova.sha256_evidencia),
                              self.r.ResultadoRecuperacaoDiario.VINCULO_DIVERGENTE)

    def test_identidade_inscricao_escopo_e_caminho_participam_do_digest(self):
        from dataclasses import replace
        outra = replace(self.identidade, diario=19)
        for args in (dict(identidade_esperada=outra, captura=replace(self.captura, identidade=outra)),
                     dict(inscricao="2" * 32), dict(caminho="outro.exe"),
                     dict(escopo=replace(self.escopo, canal="beta"))):
            with self.subTest(args=args):
                self.assertNotEqual(self.vincular(**args).sha256_evidencia, self.evidencia.sha256_evidencia)
                self.assertIs(self.avaliar(**args), self.r.ResultadoRecuperacaoDiario.VINCULO_DIVERGENTE)

    def test_referencia_e_relatorio_divergentes(self):
        from dataclasses import replace
        r = self.r.ResultadoRecuperacaoDiario
        self.assertIs(self.avaliar(sha256_esperado="0" * 64), r.VINCULO_DIVERGENTE)
        self.assertIs(self.avaliar(recuperado=replace(self.recuperado, sha256_evidencia="b" * 64)),
                      r.VINCULO_DIVERGENTE)
        self.assertIs(self.avaliar(recuperado=None), r.SEM_MARCO)

    def test_c1_permanece_obrigatorio_apos_vinculacao(self):
        from dataclasses import replace
        r = self.r.ResultadoRecuperacaoDiario
        self.assertIs(self.avaliar(identidade_depois=None), r.VINCULO_DIVERGENTE)
        self.assertIs(self.avaliar(ancora_depois=None), r.ANCORA_INDISPONIVEL)
        adiantada = replace(self.ancora, marco=replace(self.marco, revisao=3))
        self.assertIs(self.avaliar(ancora_depois=adiantada), r.ANCORA_ALTERADA)
        self.assertIs(self.avaliar(ancora_antes=adiantada, ancora_depois=adiantada), r.LOCAL_ANTERIOR)
        outro = replace(self.recuperado, marco=replace(self.marco, sha256_historico="b" * 64))
        self.assertIs(self.avaliar(recuperado=outro), r.HISTORICO_DIVERGENTE)

    def test_ancora_e_marco_coincidentes_fora_do_escopo_recusados(self):
        from dataclasses import replace
        marco = replace(self.marco, caminho="outro.exe")
        ancora = replace(self.ancora, marco=marco)
        self.assertIs(self.avaliar(ancora_antes=ancora, ancora_depois=ancora,
                                  recuperado=replace(self.recuperado, marco=marco)),
                      self.r.ResultadoRecuperacaoDiario.VINCULO_DIVERGENTE)

    def test_recusa_estrutura_invalida_mesmo_com_referencia_e_marco_validos(self):
        from dataclasses import replace
        from core.atualizacao_journal import ErroJournal
        for journal in (self.captura.journal[:-1], self.captura.journal + b"\x00"):
            with self.assertRaises(ErroJournal):
                self.avaliar(captura=replace(self.captura, journal=journal))
        with self.assertRaises(ErroJournal):
            self.avaliar(captura=replace(self.captura, banco=bytearray(self.captura.banco)))

    def test_tipos_e_ids_invalidos(self):
        from dataclasses import replace
        for args in (dict(inscricao="0" * 32), dict(captura=None), dict(escopo={}),
                     dict(caminho="../outro"), dict(identidade_esperada=None),
                     dict(sha256_esperado=None), dict(recuperado=self.marco),
                     dict(ancora_antes={}), dict(identidade_depois=False)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.avaliar(**args)
        for ident in (True, 0, 11, 12, 13, 2**64):
            with self.assertRaisesRegex(ValueError, "^vinculo_captura$"):
                self.vincular(captura=replace(self.captura, id_journal=ident))
        with self.assertRaisesRegex(ValueError, "^marco_vinculado$"):
            self.r.MarcoRecuperadoVinculado("x" * 64, self.marco)


class ProvisionamentoDiarioTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_provisionamento as p
        from core import atualizacao_autenticidade as c
        from core import atualizacao_transacao as t
        self.p, self.t = p, p.trava
        self.sid = "S-1-5-21-1-2-3-1001"
        self.pai = "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\pai"
        self.nome = self.pai + "\\nova"
        self.lock = self.nome + "\\atualizacao.lock"
        self.banco = self.nome + "\\estado-atualizacao.sqlite3"
        escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.estado = t.EstadoTransacao(c.PisoAtualizacao(escopo, 7), "equipalvo.exe",
                                       t.IdentidadeBytes(10, "a" * 64))
        self.marco = p.MarcoDiario(0, self.estado.piso, self.estado.caminho, "b" * 64)

    def backend(self, falha=None):
        from contextlib import contextmanager
        from types import SimpleNamespace
        eventos, ativos, criados = [], {self.pai}, set()
        ids = {self.nome: 11, self.lock: 12, self.banco: 13}

        def criar_diretorio(nome, sid):
            self.assertIn(self.pai, ativos)
            self.assertEqual((nome, sid), (self.nome, self.sid))
            if nome in criados:
                raise self.t.ErroTravaAtualizacao("criacao_diretorio")
            criados.add(nome)
            eventos.append("diretorio")

        @contextmanager
        def abrir(nome, *, diretorio, estabilizar=False, criar=False):
            if criar:
                self.assertIn(self.nome, ativos)
                self.assertFalse(diretorio)
                self.assertEqual(estabilizar, nome == self.banco)
                self.assertNotIn(nome, criados)
                criados.add(nome)
                eventos.append("cria_banco" if nome == self.banco else "cria_lock")
            self.assertIn(nome, criados)
            ativos.add(nome)
            try:
                yield nome
            finally:
                ativos.remove(nome)

        def identidade(h, *, diretorio, vazio=True):
            self.assertIn(h, ativos)
            self.assertEqual(diretorio, h == self.nome)
            if h == self.banco and falha == "troca" and "bootstrap" in eventos:
                return 7, 99
            if h == self.banco and falha == "volume":
                return 8, ids[h]
            if h == self.banco and "bootstrap" not in eventos:
                self.assertTrue(vazio)
            return 7, ids[h]

        def acl(h, sid, *, diretorio):
            self.assertEqual(sid, self.sid)
            if falha == "acl" and h == self.banco:
                raise self.t.ErroTravaAtualizacao("acl")

        def ausente(nome):
            return not (falha == "journal" and nome.endswith("-journal") and "bootstrap" in eventos)

        def inicializar(estado):
            self.assertEqual(estado, self.estado)
            self.assertEqual(ativos, {self.pai, self.nome, self.lock, self.banco})
            eventos.append("bootstrap")
            if falha == "bootstrap":
                raise RuntimeError("interrompido")
            return self.p.LeituraDiario(0, estado)

        diario = Mock()
        diario._inicializar_criado.side_effect = inicializar
        diario.ler.return_value = self.p.LeituraDiario(0, self.estado)
        diario.marco.return_value = self.marco
        win = SimpleNamespace(criar_diretorio_exclusivo=criar_diretorio, abrir=abrir,
                              identidade=identidade, nome=lambda h: h, validar_acl=acl, ausente=ausente)
        return win, diario, eventos, ativos, criados

    def executar(self, win, diario):
        from contextlib import ExitStack
        with ExitStack() as pilha, patch.object(self.p, "_DiarioGUID", return_value=diario):
            return self.p._provisionar(win, pilha, self.pai, self.sid, 7, "nova", self.estado)

    def test_bootstrap_sob_handles_e_releitura(self):
        win, diario, eventos, ativos, criados = self.backend()
        r = self.executar(win, diario)
        self.assertEqual((r.identidade.nome, r.identidade.diario, r.marco),
                         (self.nome, 13, self.marco))
        self.assertEqual(eventos, ["diretorio", "cria_lock", "cria_banco", "bootstrap"])
        diario.ler.assert_called_once_with()
        diario.marco.assert_called_once_with()
        self.assertEqual(ativos, {self.pai})
        self.assertEqual(criados, {self.nome, self.lock, self.banco})

    def test_diretorio_existente_nao_reutilizado(self):
        win, diario, eventos, ativos, criados = self.backend()
        criados.add(self.nome)
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^criacao_diretorio$"):
            self.executar(win, diario)
        self.assertEqual(eventos, [])
        self.assertEqual(criados, {self.nome})
        diario._inicializar_criado.assert_not_called()

    def test_acl_ou_volume_divergente_antes_sqlite(self):
        for falha, erro in (("acl", "acl"), ("volume", "identidade_provisionamento")):
            win, diario, eventos, ativos, criados = self.backend(falha)
            with self.subTest(falha=falha), self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^" + erro + "$"):
                self.executar(win, diario)
            self.assertNotIn("bootstrap", eventos)
            self.assertEqual(ativos, {self.pai})
            self.assertEqual(criados, {self.nome, self.lock, self.banco})

    def test_falha_preserva_residuos_e_recusa_nova_tentativa(self):
        for falha, erro in (("bootstrap", "interrompido"), ("troca", "identidade_provisionamento"),
                            ("journal", "auxiliar_existente")):
            win, diario, eventos, ativos, criados = self.backend(falha)
            with self.subTest(falha=falha), self.assertRaisesRegex(RuntimeError, "^" + erro + "$"):
                self.executar(win, diario)
            self.assertEqual(ativos, {self.pai})
            self.assertEqual(criados, {self.nome, self.lock, self.banco})
            diario.ler.assert_not_called()
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^criacao_diretorio$"):
                self.executar(win, diario)
            diario._inicializar_criado.assert_called_once_with(self.estado)

    def test_releitura_ou_marco_divergente_nao_retorna_identidade(self):
        from dataclasses import replace
        for campo in ("leitura", "marco"):
            win, diario, eventos, ativos, criados = self.backend()
            if campo == "leitura":
                diario.ler.return_value = self.p.LeituraDiario(1, self.estado)
            else:
                diario.marco.return_value = replace(self.marco, revisao=1)
            with self.subTest(campo=campo), self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^bootstrap_divergente$"):
                self.executar(win, diario)
            self.assertEqual(ativos, {self.pai})

    def test_api_recusa_estado_invalido_e_plataforma(self):
        with patch.object(self.p, "_pais") as pais:
            with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^bootstrap$"):
                self.p.provisionar(None, None)
            if os.name != "nt":
                with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^plataforma$"):
                    self.p.provisionar(None, self.estado)
            pais.assert_not_called()

    def test_api_encadeia_pais_retidos(self):
        from contextlib import ExitStack, contextmanager
        win, diario, eventos, ativos, criados = self.backend()
        ordem = []

        @contextmanager
        def pais(caminho):
            self.assertEqual(caminho.name, "nova")
            ordem.append("abre")
            with ExitStack() as pilha:
                yield win, pilha, self.pai, self.sid, 7
            ordem.append("fecha")

        with patch.object(self.p, "os", type("Plataforma", (), {"name": "nt"})), \
                patch.object(self.p, "_pais", pais), patch.object(self.p, "_DiarioGUID", return_value=diario):
            self.assertEqual(self.p.provisionar("C:\\pai\\nova", self.estado).marco, self.marco)
        self.assertEqual(ordem, ["abre", "fecha"])
        self.assertEqual(ativos, {self.pai})


@unittest.skipUnless(os.name == "nt", "Provisionamento por handles exclusivo do Windows")
class ProvisionamentoDiarioWindowsTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_provisionamento as p
        from core import atualizacao_armazenamento as a
        from core import atualizacao_trava as t
        from core import _acl_historico_windows as acl
        from core import atualizacao_autenticidade as c
        from core import atualizacao_transacao as m
        self.p, self.a, self.t = p, a, t
        self.win = t._Windows()
        self.sid = acl.operador()
        self.pai = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pai"
        acl.criar_privado(self.pai, self.sid)
        self.pasta = self.pai / "nova"
        escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.estado = m.EstadoTransacao(c.PisoAtualizacao(escopo, 7), "equipalvo.exe",
                                       m.IdentidadeBytes(10, "a" * 64))

    def executar(self):
        from contextlib import ExitStack
        with ExitStack() as pilha:
            h = pilha.enter_context(self.win.abrir(self.pai, diretorio=True, estabilizar=True))
            v, _ = self.win.identidade(h, diretorio=True)
            self.win.validar_acl(h, self.sid, diretorio=True, ancestral=True)
            return self.p._provisionar(self.win, pilha, self.win.nome(h), self.sid, v, "nova", self.estado)

    def test_bootstrap_real_guid_e_identidade_reaberta(self):
        from contextlib import ExitStack
        r = self.executar()
        self.assertEqual((r.marco.revisao, r.marco.piso), (0, self.estado.piso))
        self.assertEqual({p.name for p in self.pasta.iterdir()},
                         {"atualizacao.lock", "estado-atualizacao.sqlite3"})
        with ExitStack() as pilha:
            h = pilha.enter_context(self.win.abrir(self.pasta, diretorio=True, estabilizar=True))
            v, ident = self.win.identidade(h, diretorio=True)
            self.win.validar_acl(h, self.sid, diretorio=True)
            nome = self.win.nome(h)
            l = pilha.enter_context(self.win.abrir(nome + "\\atualizacao.lock", diretorio=False))
            vl, il = self.win.identidade(l, diretorio=False)
            self.assertEqual(v, vl)
            self.win.validar_acl(l, self.sid, diretorio=False)
            cadeia = self.win, nome, self.sid, v, ident, il
            with self.a._sessao_objetos(cadeia, r.identidade, self.estado.piso.escopo, self.estado.caminho) as s:
                self.assertEqual(s.ler(), self.p.LeituraDiario(0, self.estado))
                self.assertEqual(s.marco(), r.marco)

    def test_diretorio_existente_preservado(self):
        self.pasta.mkdir()
        sentinela = self.pasta / "sentinela"
        sentinela.write_bytes(b"fixture")
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^criacao_diretorio$"):
            self.executar()
        self.assertEqual(list(self.pasta.iterdir()), [sentinela])
        self.assertEqual(sentinela.read_bytes(), b"fixture")

    def test_interrupcao_antes_sqlite_preserva_banco_vazio_e_trava(self):
        with patch.object(self.p._DiarioGUID, "_inicializar_criado", side_effect=RuntimeError("fixture")):
            with self.assertRaisesRegex(RuntimeError, "^fixture$"):
                self.executar()
        lock = self.pasta / "atualizacao.lock"
        banco = self.pasta / "estado-atualizacao.sqlite3"
        self.assertEqual(lock.read_bytes(), b"")
        self.assertEqual(banco.read_bytes(), b"")
        with self.assertRaisesRegex(self.t.ErroTravaAtualizacao, "^criacao_diretorio$"):
            self.executar()
        self.assertEqual(banco.read_bytes(), b"")


class CustodiaDiarioTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_custodia as c
        from struct import pack
        self.c = c
        self.origem = c.IdentidadeArmazenamento(
            "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\privada",
            "S-1-5-21-1-2-3-1001", 7, 11, 12, 13)
        self.args = dict(inscricao="1" * 32, identidade_esperada=self.origem,
                         escopo=c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64"),
                         caminho="equipalvo.exe")
        banco = b"SQLite format 3\x00" + b"\x02\x00\x01\x01" + bytes(492)
        journal = bytes.fromhex("d9d505f920a163d7") + pack(">5I", 1, 5, 1, 512, 512)
        journal += bytes(484) + pack(">I", 1) + bytes(512) + pack(">I", 5)
        self.captura = c.CapturaDiario(self.origem, 14, banco, journal)
        self.digest = c.vincular_captura(**self.args, captura=self.captura).sha256_evidencia
        self.arquivo = c._nome(self.origem.nome, self.digest)
        self.dados = c._CAB.pack(c._MAGIC, 14, len(banco), len(journal)) + banco + journal
        self.recibo = c.ReciboCustodia(self.digest, 15)

    def backend(self, falha=None):
        from contextlib import contextmanager
        from types import SimpleNamespace
        arquivos, ativos = {}, set()
        cadeia_ativa = False

        @contextmanager
        def abrir(nome, *, diretorio, criar=False, escrever=False):
            self.assertTrue(cadeia_ativa)
            self.assertEqual(nome, self.arquivo)
            self.assertFalse(diretorio)
            self.assertEqual(criar, escrever)
            if criar:
                if nome in arquivos:
                    raise self.c.trava.ErroTravaAtualizacao("criacao_exclusiva")
                arquivos[nome] = b""
            self.assertIn(nome, arquivos)
            ativos.add(nome)
            try:
                yield nome
            finally:
                ativos.remove(nome)

        def identidade(h, *, diretorio, vazio=True):
            self.assertIn(h, ativos)
            if vazio:
                self.assertEqual(arquivos[h], b"")
            return 7, 16 if falha == "id" else 15

        def validar_acl(h, sid, *, diretorio):
            if falha == "acl":
                raise self.c.trava.ErroTravaAtualizacao("acl")

        def escrever(h, dados):
            self.assertIn(h, ativos)
            arquivos[h] = dados[:10] if falha == "escrita" else dados
            if falha == "escrita":
                raise self.c.trava.ErroTravaAtualizacao("escrita")

        def ler(h, limite):
            self.assertIn(h, ativos)
            return arquivos[h] + (b"x" if falha == "releitura" else b"")

        win = SimpleNamespace(abrir=abrir, identidade=identidade, nome=lambda h: h,
                              validar_acl=validar_acl, escrever_novo=escrever, ler_limitado=ler)

        @contextmanager
        def cadeia(pasta):
            nonlocal cadeia_ativa
            cadeia_ativa = True
            try:
                yield win, self.origem.nome, self.origem.sid, 7, 11, 12
            finally:
                cadeia_ativa = False
                self.assertFalse(ativos)

        return cadeia, arquivos

    def test_persistencia_releitura_e_recibo_externo(self):
        cadeia, arquivos = self.backend()
        with patch.object(self.c.trava, "_cadeia", cadeia), patch.object(self.c, "_capturar", return_value=self.captura):
            self.assertEqual(self.c.custodiar("fixture", **self.args), self.recibo)
            self.assertEqual(arquivos, {self.arquivo: self.dados})
            self.assertEqual(self.c.ler_custodia("fixture", **self.args, recibo=self.recibo), self.captura)
            with self.assertRaisesRegex(self.c.trava.ErroTravaAtualizacao, "^criacao_exclusiva$"):
                self.c.custodiar("fixture", **self.args)
            self.assertEqual(arquivos, {self.arquivo: self.dados})

    def test_falhas_preservam_residuos_sem_recibo(self):
        for falha, erro in (("acl", "acl"), ("escrita", "escrita"), ("releitura", "persistencia_custodia")):
            cadeia, arquivos = self.backend(falha)
            with self.subTest(falha=falha), patch.object(self.c.trava, "_cadeia", cadeia), \
                    patch.object(self.c, "_capturar", return_value=self.captura):
                with self.assertRaisesRegex(self.c.trava.ErroTravaAtualizacao, "^" + erro + "$"):
                    self.c.custodiar("fixture", **self.args)
                antes = dict(arquivos)
                self.assertIn(self.arquivo, antes)
                with self.assertRaisesRegex(self.c.trava.ErroTravaAtualizacao, "^criacao_exclusiva$"):
                    self.c.custodiar("fixture", **self.args)
                self.assertEqual(arquivos, antes)

    def test_recusa_id_ou_contexto_divergente(self):
        cadeia, arquivos = self.backend("id")
        arquivos[self.arquivo] = self.dados
        with patch.object(self.c.trava, "_cadeia", cadeia):
            with self.assertRaisesRegex(self.c.trava.ErroTravaAtualizacao, "^vinculo_custodia$"):
                self.c.ler_custodia("fixture", **self.args, recibo=self.recibo)
        cadeia, arquivos = self.backend()
        arquivos[self.arquivo] = self.dados
        args = dict(self.args, inscricao="2" * 32)
        with patch.object(self.c.trava, "_cadeia", cadeia):
            with self.assertRaisesRegex(ValueError, "^digest_custodia$"):
                self.c.ler_custodia("fixture", **args, recibo=self.recibo)

    def test_recusa_truncamento_extensao_e_adulteracao(self):
        for dados in (self.dados[:-1], self.dados + b"x", b"X" + self.dados[1:]):
            with self.assertRaisesRegex(ValueError, "^formato_custodia$"):
                self.c._decodificar(dados, self.args, self.recibo)
        dados = bytearray(self.dados)
        dados[self.c._CAB.size + 511] ^= 1
        with self.assertRaisesRegex(ValueError, "^digest_custodia$"):
            self.c._decodificar(bytes(dados), self.args, self.recibo)

    def test_captura_invalida_nao_cria_pacote(self):
        from dataclasses import replace
        cadeia, arquivos = self.backend()
        with patch.object(self.c.trava, "_cadeia", cadeia), \
                patch.object(self.c, "_capturar", return_value=replace(self.captura, journal=b"x")):
            with self.assertRaises(ValueError):
                self.c.custodiar("fixture", **self.args)
        self.assertEqual(arquivos, {})


@unittest.skipUnless(os.name == "nt", "Custodia por handles exclusiva do Windows")
class CustodiaDiarioWindowsTest(unittest.TestCase):
    def setUp(self):
        from core import _acl_historico_windows as acl
        from contextlib import contextmanager, ExitStack
        fixture = CustodiaDiarioTest()
        fixture.setUp()
        self.c = fixture.c
        self.win = self.c.trava._Windows()
        self.sid = acl.operador()
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory())) / "privada"
        acl.criar_privado(self.pasta, self.sid)
        self.lock = self.pasta / "atualizacao.lock"
        self.lock.touch(exist_ok=False)
        self.banco = self.pasta / "estado-atualizacao.sqlite3"
        self.journal = self.pasta / "estado-atualizacao.sqlite3-journal"
        self.banco.write_bytes(fixture.captura.banco)
        self.journal.write_bytes(fixture.captura.journal)

        @contextmanager
        def cadeia(pasta):
            with ExitStack() as pilha:
                w = self.win
                h = pilha.enter_context(w.abrir(pasta, diretorio=True, estabilizar=True))
                v, i = w.identidade(h, diretorio=True)
                w.validar_acl(h, self.sid, diretorio=True)
                nome = w.nome(h)
                l = pilha.enter_context(w.abrir(nome + "\\atualizacao.lock", diretorio=False))
                vl, il = w.identidade(l, diretorio=False)
                self.assertEqual(v, vl)
                w.validar_acl(l, self.sid, diretorio=False)
                yield w, nome, self.sid, v, i, il

        with cadeia(self.pasta) as info, self.win.abrir(self.banco, diretorio=False) as h:
            v, ib = self.win.identidade(h, diretorio=False, vazio=False)
            self.assertEqual(v, info[3])
            identidade = self.c.IdentidadeArmazenamento(*info[1:], ib)
        self.args = dict(fixture.args, identidade_esperada=identidade)
        self.original = (self.banco.read_bytes(), self.journal.read_bytes())
        self.enterContext(patch.object(self.c.trava, "_cadeia", cadeia))

    def test_captura_gravacao_e_releitura_real_sem_sqlite(self):
        recibo = self.c.custodiar(self.pasta, **self.args)
        c = self.c.ler_custodia(self.pasta, **self.args, recibo=recibo)
        self.assertEqual((c.banco, c.journal), self.original)
        arquivo = self.pasta / ("evidencia-" + recibo.sha256_evidencia + ".bin")
        antes = arquivo.read_bytes()
        with self.assertRaisesRegex(self.c.trava.ErroTravaAtualizacao, "^criacao_exclusiva$"):
            self.c.custodiar(self.pasta, **self.args)
        self.assertEqual(arquivo.read_bytes(), antes)
        self.assertEqual((self.banco.read_bytes(), self.journal.read_bytes()), self.original)
        adulterado = bytearray(antes)
        adulterado[self.c._CAB.size + 511] ^= 1
        arquivo.write_bytes(adulterado)
        with self.assertRaisesRegex(ValueError, "^digest_custodia$"):
            self.c.ler_custodia(self.pasta, **self.args, recibo=recibo)
        self.assertEqual((self.banco.read_bytes(), self.journal.read_bytes()), self.original)

    def test_hardlink_e_substituicao_recusados(self):
        recibo = self.c.custodiar(self.pasta, **self.args)
        arquivo = self.pasta / ("evidencia-" + recibo.sha256_evidencia + ".bin")
        alias = self.pasta / "alias.bin"
        os.link(arquivo, alias)
        with self.assertRaisesRegex(self.c.trava.ErroTravaAtualizacao, "^objeto$"):
            self.c.ler_custodia(self.pasta, **self.args, recibo=recibo)
        alias.unlink()
        arquivo.rename(alias)
        arquivo.write_bytes(alias.read_bytes())
        with self.assertRaisesRegex(self.c.trava.ErroTravaAtualizacao, "^vinculo_custodia$"):
            self.c.ler_custodia(self.pasta, **self.args, recibo=recibo)
        self.assertEqual((self.banco.read_bytes(), self.journal.read_bytes()), self.original)


class AuthenticodeSnapshotTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticode as a
        self.a = a
        self.pasta = r"C:\privada"
        self.identidade = a.IdentidadeArmazenamento(
            "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\privada",
            "S-1-5-21-1-2-3-1001", 7, 11, 12, 13)
        self.escopo = a.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.piso = a.PisoAtualizacao(self.escopo, 7)
        self.alvo = a.AlvoCandidato(self.escopo, "equipalvo.exe", 8, 7, sha256(b"fixture").hexdigest())
        self.baixado = a.CandidatoBaixadoTUF(self.alvo, self.identidade.nome + "\\candidato-8\\alvo.bin", "a" * 64)
        self.politica = a.PoliticaPublicador(self.escopo, ("b" * 64,))
        self.args = dict(baixado=self.baixado, identidade_esperada=self.identidade,
                         piso=self.piso, caminho=self.alvo.caminho, politica=self.politica,
                         sha256_cache_esperado="a" * 64)

    def backend(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        ativos = set()
        d = self.identidade.nome + "\\candidato-8"
        f = d + "\\alvo.bin"

        @contextmanager
        def abrir(nome, *, diretorio, estabilizar=False, somente_leitura=False):
            self.assertEqual((nome, estabilizar, somente_leitura), (d, True, False) if diretorio else (f, False, True))
            ativos.add(nome)
            try:
                yield nome
            finally:
                ativos.remove(nome)

        def hash_sha256(h, tamanho):
            self.assertEqual(ativos, {d, f})
            self.assertEqual(tamanho, 7)
            return self.alvo.sha256

        w = SimpleNamespace(abrir=abrir, identidade=Mock(side_effect=lambda h, **kw: (7, 14 if h == d else 15)),
                            nome=lambda h: h, validar_acl=Mock(), hash_sha256=Mock(side_effect=hash_sha256))
        cadeia = w, self.identidade.nome, self.identidade.sid, 7, 11, 12
        return w, cadeia, ativos, f

    def test_contexto_e_politica_estritos(self):
        from dataclasses import replace
        a = self.a
        self.assertEqual(a._contexto(self.pasta, self.baixado, self.identidade, self.piso,
                                     self.alvo.caminho, self.politica, "a" * 64), "candidato-8")
        for campo, valor in (("certificados", ()), ("certificados", ("x" * 64,)),
                             ("certificados", ("b" * 64, "b" * 64))):
            with self.subTest(valor=valor), self.assertRaises(a.ErroAssinaturaAtualizacao):
                replace(self.politica, **{campo: valor})
        with patch.object(a.trava, "_cadeia") as cadeia:
            for args in (dict(sha256_cache_esperado="c" * 64),
                         dict(baixado=replace(self.baixado, arquivo=r"C:\outra\alvo.bin")),
                         dict(piso=replace(self.piso, sequencia=8)), dict(caminho="outro.exe")):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    a.verificar_snapshot(self.pasta, **dict(self.args, **args))
            cadeia.assert_not_called()

    def test_aquisicao_protegida_usa_nome_guid_e_trava(self):
        from contextlib import contextmanager
        a = self.a
        w, cadeia, ativos, f = self.backend()
        w.criar_diretorio_exclusivo = Mock()
        d = self.identidade.nome + "\\candidato-8"
        retida = False

        @contextmanager
        def abrir_cadeia(pasta):
            nonlocal retida
            self.assertEqual(pasta, self.pasta)
            retida = True
            try:
                yield cadeia
            finally:
                retida = False

        def adquirir(nome, **kw):
            self.assertTrue(retida)
            self.assertEqual(nome, self.identidade.nome)
            with kw["preparar_destino"](d):
                self.assertEqual(ativos, {d})
                w.criar_diretorio_exclusivo.assert_called_once_with(d, self.identidade.sid)
            self.assertFalse(ativos)
            return self.baixado

        politica = a.PoliticaDistribuicaoTUF("https://example.invalid/metadata/",
                                           "https://example.invalid/targets/", "d" * 64)
        args = dict(identidade_esperada=self.identidade, politica=politica, raiz_inicial=b"fixture",
                    escopo=self.escopo, piso=self.piso, caminho=self.alvo.caminho,
                    sha256_cache_esperado=None, confirmar_cache=lambda *_: True)
        with patch.object(a.trava, "_cadeia", abrir_cadeia), \
                patch.object(a, "_transporte_https", return_value=object()), \
                patch.object(a, "_adquirir_tuf", side_effect=adquirir) as chamada:
            self.assertEqual(a.adquirir_tuf_protegido(self.pasta, **args), self.baixado)
            from dataclasses import replace
            args["identidade_esperada"] = replace(self.identidade, trava=99)
            with self.assertRaisesRegex(a.ErroAssinaturaAtualizacao, "^identidade_snapshot$"):
                a.adquirir_tuf_protegido(self.pasta, **args)
            chamada.assert_called_once()
        self.assertFalse(retida)

    def test_provisionamento_recusa_caminho_e_existente(self):
        a = self.a
        w, cadeia, ativos, _ = self.backend()
        d = self.identidade.nome + "\\candidato-8"
        w.criar_diretorio_exclusivo = Mock(side_effect=a.trava.ErroTravaAtualizacao("criacao_diretorio"))
        with self.assertRaisesRegex(a.ErroAssinaturaAtualizacao, "^caminho_snapshot$"):
            with a._destino_protegido(cadeia, self.identidade, d + "\\outra"):
                self.fail("nao pode criar fora do filho esperado")
        w.criar_diretorio_exclusivo.assert_not_called()
        with self.assertRaisesRegex(a.trava.ErroTravaAtualizacao, "^criacao_diretorio$"):
            with a._destino_protegido(cadeia, self.identidade, d):
                self.fail("nao pode reutilizar")
        self.assertFalse(ativos)

    def test_mesmo_handle_e_releitura(self):
        w, cadeia, ativos, f = self.backend()
        def consultar(nome, h):
            self.assertEqual(nome, f)
            self.assertEqual(h, f)
            self.assertIn(f, ativos)
            self.assertEqual(w.hash_sha256.call_count, 1)
            return "b" * 64
        r = self.a._verificar(cadeia, self.baixado, self.identidade, self.politica, "candidato-8", consultar)
        self.assertEqual((r.id_diretorio, r.id_arquivo, r.sha256_certificado), (14, 15, "b" * 64))
        self.assertEqual(w.hash_sha256.call_count, 2)
        self.assertFalse(ativos)

    def test_recusa_bytes_publicador_e_troca_de_id(self):
        for falha in ("bytes_antes", "publicador", "bytes_depois", "identidade"):
            with self.subTest(falha=falha):
                w, cadeia, ativos, _ = self.backend()
                assinatura = Mock(return_value="c" * 64 if falha == "publicador" else "b" * 64)
                if falha == "bytes_antes":
                    w.hash_sha256.side_effect = None
                    w.hash_sha256.return_value = "0" * 64
                elif falha == "bytes_depois":
                    w.hash_sha256.side_effect = [self.alvo.sha256, "0" * 64]
                elif falha == "identidade":
                    w.identidade.side_effect = [(7, 14), (7, 15), (7, 14), (7, 16)]
                with self.assertRaises(self.a.ErroAssinaturaAtualizacao):
                    self.a._verificar(cadeia, self.baixado, self.identidade, self.politica, "candidato-8", assinatura)
                self.assertEqual(assinatura.call_count, 0 if falha == "bytes_antes" else 1)
                self.assertFalse(ativos)

    def test_wintrust_recusa_nao_zero_e_fecha_estado(self):
        from ctypes import cast, POINTER
        a = self.a
        w = object.__new__(a._WinTrust)
        estados = []
        def verificar(hwnd, guid, dados):
            d = cast(dados, POINTER(a._Trust)).contents
            estados.append(d.action)
            self.assertEqual(d.flags, 0x7880)
            self.assertEqual(d.file.contents.handle, 42)
            return 1 if d.action == 1 else 0
        w.verify = verificar
        w.provider = Mock()
        with self.assertRaisesRegex(a.ErroAssinaturaAtualizacao, "^winverifytrust$"):
            w.consultar("fixture", 42)
        self.assertEqual(estados, [1, 2])
        w.provider.assert_not_called()

    def test_wintrust_recusa_assinaturas_ambiguas(self):
        from ctypes import cast, POINTER
        a = self.a
        for secondary, verified in ((1, 0), (0, 1), (0xffffffff, 0)):
            w = object.__new__(a._WinTrust)
            estados = []
            def verificar(hwnd, guid, dados):
                d = cast(dados, POINTER(a._Trust)).contents
                estados.append(d.action)
                d.state = 42
                d.settings.contents.secondary = secondary
                d.settings.contents.verified = verified
                return 0
            w.verify = verificar
            w.provider = Mock()
            with self.assertRaisesRegex(a.ErroAssinaturaAtualizacao, "^assinatura_unica$"):
                w.consultar("fixture", 42)
            self.assertEqual(estados, [1, 2])
            w.provider.assert_not_called()

    def test_wintrust_extrai_certificado_da_cadeia_aceita(self):
        from ctypes import sizeof, pointer, create_string_buffer, cast, POINTER, c_char_p, c_void_p
        a = self.a
        w = object.__new__(a._WinTrust)
        dados = create_string_buffer(b"certificado-fixture")
        cert = a._Cert(1, cast(dados, c_void_p), 19, None, None)
        pc = a._ProviderCert(sizeof(a._ProviderCert), pointer(cert))
        chain = a._Chain(sizeof(a._Chain), 0, 0)
        info = a._SignerInfo()
        info.hash.oid = a._SHA256
        s = a._Signer()
        s.size, s.cert_count, s.info, s.chain = sizeof(a._Signer), 1, pointer(info), pointer(chain)
        w.cert = Mock(return_value=pointer(pc))
        oids = (c_char_p * 1)(a._CODE)
        def eku(cert_ptr, flags, buf, size):
            self.assertEqual(flags, 2)
            cast(size, POINTER(a.D)).contents.value = sizeof(a._Usage)
            if buf is not None:
                u = cast(buf, POINTER(a._Usage)).contents
                u.count, u.oids = 1, cast(oids, POINTER(c_char_p))
            return 1
        w.eku = eku
        self.assertEqual(w._certificado(pointer(s), a._CODE), sha256(b"certificado-fixture").hexdigest())
        with self.assertRaisesRegex(a.ErroAssinaturaAtualizacao, "^eku$"):
            w._certificado(pointer(s), a._TIMESTAMP)
        chain.error = 0x40
        with self.assertRaisesRegex(a.ErroAssinaturaAtualizacao, "^cadeia_assinatura$"):
            w._certificado(pointer(s), a._CODE)


@unittest.skipUnless(os.name == "nt", "WinTrust e NTFS nativos")
class AuthenticodeSnapshotWindowsTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticode as a
        from core import _acl_historico_windows as acl
        self.a = a
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory())) / "privada"
        self.sid = acl.operador()
        acl.criar_privado(self.pasta, self.sid)
        self.win = a.trava._Windows()
        self.arquivo = self.pasta / "alvo.bin"
        self.arquivo.write_bytes(b"fixture" * 10000)

    def test_hash_handle_repetido_e_recusa_escrita(self):
        w = self.win
        with w.abrir(self.arquivo, diretorio=False, somente_leitura=True) as h:
            self.assertEqual(w.hash_sha256(h, 70000), sha256(b"fixture" * 10000).hexdigest())
            self.assertEqual(w.hash_sha256(h, 70000), sha256(b"fixture" * 10000).hexdigest())
            with self.assertRaises(self.a.trava.ErroTravaAtualizacao):
                w.hash_sha256(h, 69999)
            with self.assertRaises(OSError):
                self.arquivo.write_bytes(b"alteracao")
            with self.assertRaises(OSError):
                self.arquivo.unlink()
        self.assertEqual(self.arquivo.read_bytes(), b"fixture" * 10000)

    def test_wintrust_real_recusa_arquivo_sem_assinatura(self):
        with self.win.abrir(self.arquivo, diretorio=False, somente_leitura=True) as h:
            with self.assertRaises(self.a.ErroAssinaturaAtualizacao):
                self.a._WinTrust().consultar(self.win.nome(h), h)
        self.assertEqual(self.arquivo.read_bytes(), b"fixture" * 10000)

    def test_provisionamento_explicito_e_acl_sem_relaxamento(self):
        a, w = self.a, self.win
        herdado = self.pasta / "herdado"
        herdado.mkdir()
        with w.abrir(herdado, diretorio=True, estabilizar=True) as h:
            with self.assertRaises(a.trava.ErroTravaAtualizacao):
                w.validar_acl(h, self.sid, diretorio=True)
        with w.abrir(self.pasta, diretorio=True, estabilizar=True) as pai:
            nome = w.nome(pai)
            v, i = w.identidade(pai, diretorio=True)
            lock, banco = self.pasta / "atualizacao.lock", self.pasta / "estado-atualizacao.sqlite3"
            lock.touch(exist_ok=False)
            banco.touch(exist_ok=False)
            with w.abrir(lock, diretorio=False) as l, w.abrir(banco, diretorio=False) as b:
                il, ib = w.identidade(l, diretorio=False)[1], w.identidade(b, diretorio=False)[1]
                identidade = a.IdentidadeArmazenamento(nome, self.sid, v, i, il, ib)
                cadeia = w, nome, self.sid, v, i, il
                destino = nome + "\\candidato-8"
                with a._destino_protegido(cadeia, identidade, destino):
                    Path(destino, "alvo.bin").write_bytes(b"fixture")
                with w.abrir(destino, diretorio=True, estabilizar=True) as h:
                    w.validar_acl(h, self.sid, diretorio=True)
                with self.assertRaisesRegex(a.trava.ErroTravaAtualizacao, "^criacao_diretorio$"):
                    with a._destino_protegido(cadeia, identidade, destino):
                        self.fail("nao pode reutilizar")
                self.assertEqual(Path(destino, "alvo.bin").read_bytes(), b"fixture")


if __name__ == "__main__":
    unittest.main()
