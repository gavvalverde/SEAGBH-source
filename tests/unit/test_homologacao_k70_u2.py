"""Ensaios TUF reais propostos: chaves efêmeras, sem rede, sem executáveis."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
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

    def publicar(self, versao=1, *, custom=None, expirar=None, papel_incorreto=False):
        def vence(papel):
            return self.agora - timedelta(days=1) if papel == expirar else self.validade

        digest = sha256(CONTEUDO).hexdigest()
        alvo = TargetFile(len(CONTEUDO), {"sha256": digest}, CAMINHO,
                          {"custom": dict(CUSTOM if custom is None else custom)})
        targets = assinar(Targets(version=versao, expires=vence("targets"),
                                  targets={CAMINHO: alvo}),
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
        self.recusar(exceptions.RepositoryError)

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
        self.recusar(exceptions.RepositoryError)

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

    def test_rotacao_sem_limiar_anterior(self):
        novas = [CryptoSigner.generate_ed25519() for _ in range(3)]
        self.repo.publicacoes[METADADOS + "2.root.json"] = self.repo.raiz(
            2, novas, self.repo.raizes[:1] + novas[:2])
        self.recusar(exceptions.RepositoryError)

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
        with self.assertRaises(exceptions.RepositoryError):
            self.cliente(cache_existente=True).refresh()
        self.assertFalse((self.pasta / "fixture.bin").exists())


if __name__ == "__main__":
    unittest.main()
