"""Ensaios TUF reais propostos: chaves efêmeras, sem rede, sem executáveis."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256, sha512
from pathlib import Path
import sys
import tempfile
import unittest

from securesystemslib.signer import CryptoSigner
from tuf.api import exceptions
from tuf.api.metadata import Metadata, MetaFile, Root, Snapshot, TargetFile, Targets, Timestamp

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from core.atualizacao_autenticidade import (
    ErroContratoAtualizacao, EscopoAtualizacao, PisoAtualizacao,
)
from tools.homologacao_k70_u2.laboratorio import (
    ALVOS, METADADOS, TransporteSintetico, cliente_sintetico, consultar_e_verificar,
)


CONTEUDO = b"fixture inerte K70-U2B"
CAMINHO = "estavel/windows/amd64/fixture.bin"
CUSTOM = dict(produto="equipalvo", canal="estavel", plataforma="windows",
              arquitetura="amd64", sequencia=8)


def assinar(payload, signers):
    md = Metadata(payload)
    for signer in signers:
        md.sign(signer, append=True)
    return md.to_bytes()


class Repositorio:
    def __init__(self):
        self.agora = datetime.now(timezone.utc)
        self.validade = self.agora + timedelta(days=2)
        self.raizes = [CryptoSigner.generate_ed25519() for _ in range(3)]
        self.papeis = {p: CryptoSigner.generate_ed25519()
                      for p in ("timestamp", "snapshot", "targets")}
        self.bootstrap = self.raiz(1, self.raizes, self.raizes[:2])
        self.publicacoes = {}

    def raiz(self, versao, chaves, assinantes, *, validade=None):
        root = Root(version=versao, expires=validade if validade is not None else self.validade,
                    consistent_snapshot=True)
        for signer in chaves:
            root.add_key(signer.public_key, "root")
        root.roles["root"].threshold = 2
        for papel, signer in self.papeis.items():
            root.add_key(signer.public_key, papel)
        return assinar(root, assinantes)

    def publicar(self, versao=1, *, custom=None, expirar=None, papel_incorreto=False,
                 hashes=None, incluir_alvo=True):
        def vence(papel):
            return self.agora - timedelta(days=1) if papel == expirar else self.validade

        digest = sha256(CONTEUDO).hexdigest()
        alvo = TargetFile(len(CONTEUDO), {"sha256": digest} if hashes is None else hashes, CAMINHO,
                          {"custom": dict(CUSTOM if custom is None else custom)})
        targets = assinar(Targets(version=versao, expires=vence("targets"),
                                  targets={CAMINHO: alvo} if incluir_alvo else {}),
                          [self.papeis["snapshot" if papel_incorreto else "targets"]])
        snapshot = assinar(Snapshot(version=versao, expires=vence("snapshot"),
                                   meta={"targets.json": MetaFile.from_data(
                                       versao, targets, ["sha256"])}),
                           [self.papeis["snapshot"]])
        timestamp = assinar(Timestamp(version=versao, expires=vence("timestamp"),
                                    snapshot_meta=MetaFile.from_data(
                                        versao, snapshot, ["sha256"])),
                            [self.papeis["timestamp"]])
        diretorio, nome = CAMINHO.rsplit("/", 1)
        self.url_alvo = ALVOS + diretorio + "/" + digest + "." + nome
        self.publicacoes.update({
            METADADOS + f"{versao}.targets.json": targets,
            METADADOS + f"{versao}.snapshot.json": snapshot,
            METADADOS + "timestamp.json": timestamp,
            self.url_alvo: CONTEUDO,
        })


class LaboratorioTufTest(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.pasta / "cache"
        self.cache.mkdir()
        self.repo = Repositorio()
        self.repo.publicar()
        self.escopo = EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.piso = PisoAtualizacao(self.escopo, 7)

    def cliente(self, *, cache_existente=False):
        self.transporte = TransporteSintetico(self.repo.publicacoes)
        return cliente_sintetico(self.cache, None if cache_existente else self.repo.bootstrap,
                                 self.transporte)

    def verificar(self):
        return consultar_e_verificar(self.cliente(), escopo=self.escopo, piso=self.piso,
                                     caminho=CAMINHO, pasta=self.pasta)

    def recusar(self, erro):
        with self.assertRaises(erro):
            self.verificar()
        self.assertFalse((self.pasta / "fixture.bin").exists())

    def test_nominal_assinaturas_e_bytes(self):
        candidato, arquivo = self.verificar()
        self.assertEqual(arquivo.read_bytes(), CONTEUDO)
        self.assertEqual(candidato.sha256, sha256(CONTEUDO).hexdigest())
        self.assertEqual(candidato.sequencia, 8)
        self.assertEqual(self.piso.sequencia, 7)

    def test_papel_errado_mesmo_com_metadados_consistentes(self):
        self.repo.publicar(papel_incorreto=True)
        self.recusar(exceptions.UnsignedMetadataError)

    def test_timestamp_expirado(self):
        self.repo.publicar(expirar="timestamp")
        self.recusar(exceptions.ExpiredMetadataError)

    def test_snapshot_expirado(self):
        self.repo.publicar(expirar="snapshot")
        self.recusar(exceptions.ExpiredMetadataError)

    def test_targets_expirado(self):
        self.repo.publicar(expirar="targets")
        self.recusar(exceptions.ExpiredMetadataError)

    def test_targets_acima_do_comprimento_assinado(self):
        url = METADADOS + "1.targets.json"
        self.repo.publicacoes[url] += b" "
        self.recusar(exceptions.DownloadLengthMismatchError)

    def test_mistura_de_targets_validamente_assinado_com_mesmo_comprimento(self):
        url = METADADOS + "1.targets.json"
        original = self.repo.publicacoes[url]
        # Outra publicação autêntica do mesmo papel e versão, mas não a
        # publicação cujo hash foi assinado pelo snapshot original.
        self.repo.publicar(custom=dict(CUSTOM, sequencia=9))
        alternativo = self.repo.publicacoes[url]
        self.assertEqual(len(alternativo), len(original))
        self.assertNotEqual(alternativo, original)
        # Reconstrói a cadeia original, conservando apenas targets alternativo.
        self.repo.publicar()
        self.assertEqual(self.repo.publicacoes[url], original)
        self.repo.publicacoes[url] = alternativo
        self.recusar(exceptions.LengthOrHashMismatchError)
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)

    def test_bytes_adulterados_mesmo_comprimento(self):
        self.repo.publicacoes[self.repo.url_alvo] = b"x" * len(CONTEUDO)
        self.recusar(exceptions.LengthOrHashMismatchError)

    def test_todos_os_hashes_corretos(self):
        self.repo.publicar(hashes={"sha256": sha256(CONTEUDO).hexdigest(),
                                   "sha512": sha512(CONTEUDO).hexdigest()})
        _, arquivo = self.verificar()
        self.assertEqual(arquivo.read_bytes(), CONTEUDO)

    def test_sha256_correto_mas_sha512_incorreto(self):
        self.repo.publicar(hashes={"sha256": sha256(CONTEUDO).hexdigest(),
                                   "sha512": "0" * 128})
        self.recusar(exceptions.LengthOrHashMismatchError)

    def test_bytes_menores_que_comprimento_assinado(self):
        self.repo.publicacoes[self.repo.url_alvo] = CONTEUDO[:-1]
        self.recusar(exceptions.LengthOrHashMismatchError)

    def test_bytes_maiores_que_comprimento_assinado(self):
        self.repo.publicacoes[self.repo.url_alvo] = CONTEUDO + b"x"
        self.recusar(exceptions.DownloadLengthMismatchError)

    def test_alvo_ausente_dos_metadados_autenticados(self):
        self.repo.publicar(incluir_alvo=False)
        with self.assertRaisesRegex(ValueError, "^alvo_ausente$"):
            self.verificar()
        self.assertFalse((self.pasta / "fixture.bin").exists())
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)

    def test_alvo_ausente_do_transporte(self):
        del self.repo.publicacoes[self.repo.url_alvo]
        self.recusar(exceptions.DownloadHTTPError)
        self.assertIn(self.repo.url_alvo, self.transporte.consultas)

    def test_alvo_autenticado_de_outro_canal(self):
        self.repo.publicar(custom=dict(CUSTOM, canal="beta"))
        self.recusar(ErroContratoAtualizacao)
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)

    def test_alvo_autenticado_com_sequencia_igual(self):
        self.repo.publicar(custom=dict(CUSTOM, sequencia=7))
        self.recusar(ErroContratoAtualizacao)
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)

    def test_rotacao_raiz_duplo_limiar(self):
        novas = [CryptoSigner.generate_ed25519() for _ in range(3)]
        self.repo.publicacoes[METADADOS + "2.root.json"] = self.repo.raiz(
            2, novas, self.repo.raizes[:2] + novas[:2])
        self.verificar()
        self.assertIn(METADADOS + "2.root.json", self.transporte.consultas)

    def test_raiz_rotacionada_persiste_apos_reabertura(self):
        novas = [CryptoSigner.generate_ed25519() for _ in range(3)]
        raiz2 = self.repo.raiz(2, novas, self.repo.raizes[:2] + novas[:2])
        self.repo.publicacoes[METADADOS + "2.root.json"] = raiz2
        self.cliente().refresh()
        self.assertEqual((self.cache / "root.json").read_bytes(), raiz2)
        # O servidor nao precisa fornecer novamente root 2: ela esta no cache.
        del self.repo.publicacoes[METADADOS + "2.root.json"]
        self.cliente(cache_existente=True).refresh()
        self.assertNotIn(METADADOS + "2.root.json", self.transporte.consultas)
        self.assertEqual((self.cache / "root.json").read_bytes(), raiz2)

    def test_raiz_antiga_reapresentada_como_sucessora(self):
        novas = [CryptoSigner.generate_ed25519() for _ in range(3)]
        raiz2 = self.repo.raiz(2, novas, self.repo.raizes[:2] + novas[:2])
        self.repo.publicacoes[METADADOS + "2.root.json"] = raiz2
        self.cliente().refresh()
        # Raiz de versao 1 assinada pelas chaves atuais: assinatura valida,
        # mas versao invalida para o proximo passo de rotacao.
        self.repo.publicacoes[METADADOS + "3.root.json"] = self.repo.raiz(
            1, novas, novas[:2])
        with self.assertRaises(exceptions.BadVersionNumberError):
            self.cliente(cache_existente=True).refresh()
        self.assertEqual((self.cache / "root.json").read_bytes(), raiz2)

    def test_rotacao_sem_limiar_anterior(self):
        novas = [CryptoSigner.generate_ed25519() for _ in range(3)]
        self.repo.publicacoes[METADADOS + "2.root.json"] = self.repo.raiz(
            2, novas, self.repo.raizes[:1] + novas[:2])
        self.recusar(exceptions.UnsignedMetadataError)

    def test_rotacao_sem_limiar_novo(self):
        novas = [CryptoSigner.generate_ed25519() for _ in range(3)]
        self.repo.publicacoes[METADADOS + "2.root.json"] = self.repo.raiz(
            2, novas, self.repo.raizes[:2] + novas[:1])
        self.recusar(exceptions.UnsignedMetadataError)

    def test_raiz_expirada_sem_rotacao(self):
        self.repo.bootstrap = self.repo.raiz(
            1, self.repo.raizes, self.repo.raizes[:2],
            validade=self.repo.agora - timedelta(days=1))
        self.recusar(exceptions.ExpiredMetadataError)

    def test_rollback_timestamp_com_cache_da_mesma_fixture(self):
        antigo = dict(self.repo.publicacoes)
        self.repo.publicar(versao=2)
        self.cliente().refresh()
        self.repo.publicacoes = antigo
        with self.assertRaises(exceptions.BadVersionNumberError):
            self.cliente(cache_existente=True).refresh()
        self.assertFalse((self.pasta / "fixture.bin").exists())


class CacheTransporteTufTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticidade as c
        self.c = c
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raiz = b"raiz local inerte"
        self.politica = c.PoliticaDistribuicaoTUF(METADADOS, ALVOS, sha256(self.raiz).hexdigest())
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")

    def cache(self, *, hardlink=False):
        import os
        pasta = self.pasta / "tuf-cache"
        pasta.mkdir()
        (pasta / "root_history").mkdir()
        raiz = pasta / "root_history" / "1.root.json"
        raiz.write_bytes(self.raiz)
        if hardlink:
            os.link(raiz, pasta / "root.json")
        else:
            try:
                (pasta / "root.json").symlink_to(Path("root_history") / raiz.name)
            except OSError as e:
                if getattr(e, "winerror", None) != 1314:
                    raise
                os.link(raiz, pasta / "root.json")
        for nome in ("timestamp.json", "snapshot.json", "targets.json"):
            (pasta / nome).write_bytes(nome.encode("ascii"))
        return pasta

    def recibo(self, cache, **alteracoes):
        args = dict(politica=self.politica, escopo=self.escopo, caminho=CAMINHO)
        args.update(alteracoes)
        return self.c._recibo_cache_tuf(cache, 1, **args)

    def test_receipt_cobre_bytes_e_contexto(self):
        from dataclasses import replace
        cache = self.cache(hardlink=True)
        digest = self.recibo(cache)
        self.assertNotEqual(digest, self.recibo(cache, caminho="outro.exe"))
        self.assertNotEqual(digest, self.recibo(cache, escopo=replace(self.escopo, canal="beta")))
        self.assertNotEqual(digest, self.recibo(cache, politica=replace(self.politica, alvos="https://outro.invalid/targets/")))
        (cache / "targets.json").write_bytes(b"outros metadados")
        self.assertNotEqual(digest, self.recibo(cache))

    def test_alias_exclusivo_e_inventario(self):
        import os
        cache = self.cache()
        digest = self.recibo(cache)
        (cache / "root.json").unlink()
        (cache / "root.json").write_bytes(self.raiz)
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^alias_raiz_tuf$"):
            self.recibo(cache)
        (cache / "root.json").unlink()
        os.link(cache / "root_history" / "1.root.json", cache / "root.json")
        self.assertEqual(self.recibo(cache), digest)
        (cache / "extra.json").write_bytes(b"x")
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^inventario_cache_tuf$"):
            self.recibo(cache)
        (cache / "extra.json").unlink()
        (cache / "root_history" / "3.root.json").write_bytes(b"x")
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^historico_raiz_tuf$"):
            self.recibo(cache)

    def test_link_adicional_e_raiz_trocada(self):
        import os
        cache = self.cache(hardlink=True)
        os.link(cache / "targets.json", self.pasta / "alias.bin")
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^objeto_cache_tuf$"):
            self.recibo(cache)
        (self.pasta / "alias.bin").unlink()
        (cache / "root_history" / "1.root.json").write_bytes(b"raiz substituida")
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^raiz_inicial_tuf$"):
            self.recibo(cache)

    def test_origens_e_urls_canonicas(self):
        from dataclasses import replace
        for base in ("http://tuf.example.invalid/metadata/", "https://tuf.example.invalid/../",
                     "https://tuf.example.invalid/metadata/?x=1", "https://tuf.example.invalid:443/m/",
                     "https://tuf.example.invalid@outra.invalid/m/", ALVOS):
            with self.subTest(base=base), self.assertRaises(self.c.ErroContratoAtualizacao):
                replace(self.politica, metadados=base)
        for url in (METADADOS + "../x", METADADOS + "%2e%2e/x", METADADOS + "x?y=1",
                    METADADOS + "x\\y", METADADOS + "x.", "https://outra.invalid/metadata/x"):
            with self.subTest(url=url), self.assertRaises(self.c.ErroContratoAtualizacao):
                self.c._url_tuf(self.politica, url)
        self.assertEqual(self.c._url_tuf(self.politica, ALVOS + "a/" + "f" * 128 + ".fixture.bin"), 2**30)

    def transporte(self, *, corpo=b"abc", headers=None, erro=None, url=None):
        from email.message import Message
        from io import BytesIO
        from unittest.mock import Mock, patch
        class Resposta(BytesIO):
            status = 200
            def geturl(self):
                return METADADOS + "timestamp.json" if url is None else url
        resposta = Resposta(corpo)
        resposta.headers = Message()
        for k, v in (headers or []):
            resposta.headers[k] = v
        opener = Mock()
        if erro is None:
            opener.open.return_value = resposta
        else:
            opener.open.side_effect = erro
        with patch("urllib.request.build_opener", return_value=opener) as montar:
            transporte = self.c._transporte_https(self.politica, self.pasta)
        # Proxy vazio, redirecionamento bloqueado e TLS com verificacao.
        proxy, redirect, https = montar.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirect.redirect_request(None, None, 302, None, None, "https://outra.invalid/"))
        self.assertTrue(https._context.check_hostname)
        return transporte, opener, resposta

    def test_transporte_nominal_e_limite_assinado(self):
        t, o, r = self.transporte(headers=[("Content-Length", "3")])
        self.assertEqual(t.download_bytes(METADADOS + "timestamp.json", 3), b"abc")
        self.assertTrue(r.closed)
        self.assertEqual(o.open.call_args.kwargs["timeout"], 15)
        t, o, r = self.transporte(corpo=b"abcd")
        with self.assertRaises(exceptions.DownloadLengthMismatchError):
            t.download_bytes(METADADOS + "timestamp.json", 3)
        self.assertTrue(r.closed)

    def test_transporte_recusa_cabecalhos_e_redirecionamento(self):
        for headers in ([('Content-Encoding', 'gzip')], [('Content-Length', '3'), ('Content-Length', '3')],
                        [('Transfer-Encoding', 'chunked'), ('Content-Length', '3')], [('Content-Length', '4')]):
            t, _, r = self.transporte(headers=headers)
            with self.subTest(headers=headers), self.assertRaises(exceptions.DownloadError):
                t.download_bytes(METADADOS + "timestamp.json", 5)
            self.assertTrue(r.closed)
        t, _, r = self.transporte(url="https://outra.invalid/metadata/timestamp.json")
        with self.assertRaises(exceptions.DownloadError):
            t.download_bytes(METADADOS + "timestamp.json", 5)
        self.assertTrue(r.closed)

    def test_transporte_so_404_e_ausencia(self):
        from urllib.error import HTTPError
        from io import BytesIO
        for status in (302, 403, 404, 500):
            corpo = BytesIO(b"erro")
            t, _, _ = self.transporte(erro=HTTPError(METADADOS + "2.root.json", status, "erro", {}, corpo))
            with self.subTest(status=status), self.assertRaises(exceptions.DownloadError) as erro:
                t.download_bytes(METADADOS + "2.root.json", 512000)
            self.assertEqual(isinstance(erro.exception, exceptions.DownloadHTTPError), status == 404)
            self.assertTrue(corpo.closed)


class AquisicaoTufTest(unittest.TestCase):
    def setUp(self):
        from core import atualizacao_autenticidade as c
        self.c = c
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = Repositorio()
        self.repo.publicar()
        self.escopo = c.EscopoAtualizacao("equipalvo", "estavel", "windows", "amd64")
        self.piso = c.PisoAtualizacao(self.escopo, 7)
        self.politica = c.PoliticaDistribuicaoTUF(METADADOS, ALVOS, sha256(self.repo.bootstrap).hexdigest())
        self.recibo = None
        self.confirmacoes = []

    def confirmar(self, anterior, novo):
        self.assertEqual(anterior, self.recibo)
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
        self.confirmacoes.append((anterior, novo))
        self.recibo = novo
        return True  # autoridade simulada, nao prova de persistencia independente

    def adquirir(self, **alteracoes):
        self.transporte = TransporteSintetico(self.repo.publicacoes)
        args = dict(pasta=self.pasta, politica=self.politica, raiz_inicial=self.repo.bootstrap,
                    escopo=self.escopo, piso=self.piso, caminho=CAMINHO,
                    sha256_cache_esperado=self.recibo, confirmar_cache=self.confirmar,
                    transporte=self.transporte)
        args.update(alteracoes)
        return self.c._adquirir_tuf(**args)

    def test_aquisicao_e_reabertura_sem_sobrescrita(self):
        primeiro = self.adquirir()
        self.assertEqual(primeiro.alvo.sequencia, 8)
        self.assertEqual(Path(primeiro.arquivo).read_bytes(), CONTEUDO)
        self.assertEqual(primeiro.sha256_cache, self.recibo)
        with self.assertRaises(FileExistsError):
            self.adquirir()
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
        self.assertEqual(Path(primeiro.arquivo).read_bytes(), CONTEUDO)
        self.repo.publicar(versao=2, custom=dict(CUSTOM, sequencia=9))
        segundo = self.adquirir(piso=self.c.PisoAtualizacao(self.escopo, 8))
        self.assertEqual(segundo.alvo.sequencia, 9)
        self.assertNotEqual(segundo.sha256_cache, primeiro.sha256_cache)
        self.assertNotEqual(segundo.arquivo, primeiro.arquivo)

    def test_cache_adulterado_ou_perdido_sem_fallback(self):
        import shutil
        self.adquirir()
        cache = self.pasta / "tuf-cache"
        alvo = cache / "timestamp.json"
        alvo.write_bytes(alvo.read_bytes() + b" ")
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^recibo_cache_tuf$"):
            self.adquirir()
        self.assertEqual(self.transporte.consultas, [])
        with self.assertRaises(FileExistsError):
            self.adquirir(sha256_cache_esperado=None)
        self.assertEqual(self.transporte.consultas, [])
        shutil.rmtree(cache)  # somente fixture descartavel
        with self.assertRaises(FileNotFoundError):
            self.adquirir()
        self.assertEqual(self.transporte.consultas, [])
        self.assertFalse(cache.exists())

    def test_confirmacao_cache_obrigatoria_antes_do_download(self):
        for resposta in (False, 1, None):
            area = self.pasta / str(resposta)
            area.mkdir()
            with self.subTest(resposta=resposta), self.assertRaisesRegex(
                    self.c.ErroContratoAtualizacao, "^confirmacao_cache_tuf$"):
                self.adquirir(pasta=area, confirmar_cache=lambda a, n: resposta)
            self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
            self.assertFalse((area / "candidato-8").exists())
            self.assertTrue((area / "tuf-cache" / "timestamp.json").exists())

    def test_download_invalido_preserva_recibo_e_residuos(self):
        self.repo.publicacoes[self.repo.url_alvo] = b"x" * len(CONTEUDO)
        with self.assertRaises(exceptions.LengthOrHashMismatchError):
            self.adquirir()
        self.assertIsNotNone(self.recibo)
        self.assertTrue((self.pasta / "candidato-8").is_dir())
        self.assertFalse((self.pasta / "candidato-8" / "alvo.bin").exists())
        self.repo.publicar()
        with self.assertRaises(FileExistsError):
            self.adquirir()
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)

    def test_releitura_dos_bytes_persistidos(self):
        from tuf.ngclient import Updater
        from unittest.mock import patch
        original = Updater.download_target
        def adulterar(cliente, alvo, *, filepath):
            resultado = original(cliente, alvo, filepath=filepath)
            Path(filepath).write_bytes(b"x" * len(CONTEUDO))
            return resultado
        with patch.object(Updater, "download_target", adulterar), self.assertRaises(exceptions.LengthOrHashMismatchError):
            self.adquirir()
        self.assertIsNotNone(self.recibo)

    def test_rollback_timestamp_cache_confirmado(self):
        antiga = dict(self.repo.publicacoes)
        self.repo.publicar(versao=2, custom=dict(CUSTOM, sequencia=9))
        self.adquirir()
        self.repo.publicacoes = antiga
        with self.assertRaises(exceptions.BadVersionNumberError):
            self.adquirir()
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)

    def test_piso_e_escopo_antes_do_download(self):
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^replay_ou_downgrade$"):
            self.adquirir(piso=self.c.PisoAtualizacao(self.escopo, 8))
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
        self.repo.publicar(versao=2, custom=dict(CUSTOM, canal="beta"))
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^escopo$"):
            self.adquirir()
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
        self.assertFalse((self.pasta / "candidato-8").exists())

    def test_rotacao_reutiliza_historico_da_raiz(self):
        novas = [CryptoSigner.generate_ed25519() for _ in range(3)]
        self.repo.publicacoes[METADADOS + "2.root.json"] = self.repo.raiz(2, novas, self.repo.raizes[:2] + novas[:2])
        primeiro = self.adquirir()
        self.assertTrue((self.pasta / "tuf-cache" / "root_history" / "2.root.json").is_file())
        del self.repo.publicacoes[METADADOS + "2.root.json"]
        self.repo.publicar(versao=2, custom=dict(CUSTOM, sequencia=9))
        segundo = self.adquirir()
        self.assertNotIn(METADADOS + "2.root.json", self.transporte.consultas)
        self.assertNotEqual(primeiro.sha256_cache, segundo.sha256_cache)

    def test_rotacao_autentica_mas_politica_enfraquecida(self):
        raiz = Metadata.from_bytes(self.repo.bootstrap).signed
        raiz.version = 2
        raiz.roles["root"].threshold = 1
        self.repo.publicacoes[METADADOS + "2.root.json"] = assinar(raiz, self.repo.raizes[:2])
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^politica_raiz_tuf$"):
            self.adquirir()
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
        self.assertEqual(self.confirmacoes, [])

    def test_assinatura_expiracao_e_pino_inicial(self):
        from dataclasses import replace
        with self.assertRaisesRegex(self.c.ErroContratoAtualizacao, "^contexto_tuf$"):
            self.adquirir(politica=replace(self.politica, sha256_raiz="0" * 64))
        self.assertEqual(self.transporte.consultas, [])
        self.repo.publicar(papel_incorreto=True)
        area = self.pasta / "assinatura"
        area.mkdir()
        with self.assertRaises(exceptions.UnsignedMetadataError):
            self.adquirir(pasta=area)
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
        self.repo.publicar(expirar="timestamp")
        area = self.pasta / "expiracao"
        area.mkdir()
        with self.assertRaises(exceptions.ExpiredMetadataError):
            self.adquirir(pasta=area)
        self.assertNotIn(self.repo.url_alvo, self.transporte.consultas)
        self.assertEqual(self.confirmacoes, [])


if __name__ == "__main__":
    unittest.main()
