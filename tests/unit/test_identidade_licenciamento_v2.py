"""Identidade protegida e integração sintética. Nenhum dado operacional."""
from dataclasses import asdict, replace
import os
import subprocess
import sys
import unittest
from unittest.mock import Mock
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.adaptador_cliente_lab import AdaptadorClienteLab, verificar_por_protocolo
from tools.licenciamento_v2.cliente_lab import ClienteLicenciamentoLab
from tools.licenciamento_v2.dpapi import DPAPIUsuario
from tools.licenciamento_v2.identidade_lab import IdentidadeInstalacaoLab
from tests.unit import test_autoridade_licenciamento_v2 as fixtures


class ProtetorFixture:
    """Simulação explícita, com chave efêmera apenas em memória."""
    def __init__(self):
        self.aes = AESGCM(AESGCM.generate_key(bit_length=256))

    def proteger(self, dados, entropia):
        nonce = os.urandom(12)
        return nonce + self.aes.encrypt(nonce, dados, entropia)

    def desproteger(self, dados, entropia):
        try:
            return self.aes.decrypt(dados[:12], dados[12:], entropia)
        except InvalidTag:
            raise p.Recusa("protecao_invalida") from None


class IdentidadeTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AutoridadeTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.did = str(uuid4())
        self.protetor = ProtetorFixture()
        self.id = self.identidade()
        self.pub = self.id.provisionar()
        self.digest = p._digest(self.pub)
        self.f.a.cadastrar_dispositivo(self.f.licenca, self.did, self.pub)

    def identidade(self, pasta=None, dispositivo=None, protetor=None):
        return IdentidadeInstalacaoLab(pasta or self.f.area/"identidade",
            autoridade=self.f.raiz.autoridade, dispositivo=dispositivo or self.did,
            protetor=protetor or self.protetor)

    def assinatura(self, desafio, identidade=None):
        return (identidade or self.id).responder(desafio, empresa=self.f.empresa,
            licenca=self.f.licenca, esperado=self.digest, agora=self.f.t)

    def adaptador(self):
        d = self.f.a.iniciar(self.f.licenca, self.did)
        pacote = self.f.a.responder(d.nonce, self.assinatura(d))
        ref = self.f.a.referencia(self.f.licenca, self.did)
        reg = RegistroAutoridade(self.f.area/"c-espelho", self.f.area/"c-ref",
                                  identidade="lab-seg02d-"+ref.ativacao)
        c = ClienteLicenciamentoLab(reg, self.f.raiz, empresa=ref.empresa,
             licenca=ref.licenca, ativacao=ref.ativacao, dispositivo=ref.dispositivo,
             posse_sha256=ref.posse_sha256, relogio=lambda: self.f.t)
        c.provisionar()
        c.sincronizar(referencia=ref, **asdict(pacote))
        return AdaptadorClienteLab(c, self.identidade(), self.f.a)

    def test_reabrir_e_prova_de_posse(self):
        d = self.f.a.iniciar(self.f.licenca, self.did)
        reaberta = self.identidade()
        self.assertEqual(reaberta.publica(self.digest), self.pub)
        pacote = self.f.a.responder(d.nonce, self.assinatura(d, reaberta))
        self.f.verificar(pacote, self.did)

    def test_provisionamento_nao_sobrescreve(self):
        with self.assertRaisesRegex(p.Recusa, "identidade_existente"):
            self.identidade().provisionar()
        self.assertEqual(self.id.publica(self.digest), self.pub)

    def test_perda_nao_recria(self):
        caminho = self.id.pasta/"identidade-v2.protegida"
        caminho.unlink()
        with self.assertRaisesRegex(p.Recusa, "identidade_indisponivel"):
            self.identidade().publica(self.digest)
        self.assertFalse(caminho.exists())

    def test_corrompida_nao_recria(self):
        caminho = self.id.pasta/"identidade-v2.protegida"
        bruto = caminho.read_bytes()
        ruim = bruto[:-1]+bytes([bruto[-1]^1])
        caminho.write_bytes(ruim)
        with self.assertRaises(p.Recusa):
            self.identidade().publica(self.digest)
        self.assertEqual(caminho.read_bytes(), ruim)

    def test_substituicao_com_blob_valido(self):
        outra = self.identidade(pasta=self.f.area/"outra")
        nova = outra.provisionar()
        self.assertNotEqual(nova, self.pub)
        (self.id.pasta/"identidade-v2.protegida").write_bytes(
            (outra.pasta/"identidade-v2.protegida").read_bytes())
        with self.assertRaisesRegex(p.Recusa, "identidade_divergente"):
            self.id.publica(self.digest)

    def test_copia_para_outro_dispositivo(self):
        with self.assertRaisesRegex(p.Recusa, "protecao_invalida"):
            self.identidade(dispositivo=str(uuid4())).publica(self.digest)

    def test_desafio_invalido_nao_assina(self):
        d = self.f.a.iniciar(self.f.licenca, self.did)
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.assinatura(replace(d, mensagem=b"arbitraria"))
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.assinatura(replace(d, nonce="b"*64))
        self.f.t += 60
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.assinatura(d)

    def test_renovacao_e_offline_com_identidade_reaberta(self):
        a = self.adaptador()
        self.f.t += 1
        ev = a.renovar()
        self.assertEqual(ev.revisao_estado, 2)
        self.assertEqual(a.verificar_offline(), ev)

    def test_revogacao_online_nao_reutiliza_cache(self):
        a = self.adaptador()
        self.f.a.revogar(self.f.licenca)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            a.renovar()
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            a.verificar_offline()

    def test_falha_de_assinador_nao_reutiliza_cache(self):
        a = self.adaptador()
        a.autoridade = self.f.replica(lambda *args: b"")
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            a.renovar()
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            a.verificar_offline()

    def test_sem_chave_nao_autoriza_offline(self):
        a = self.adaptador()
        (self.id.pasta/"identidade-v2.protegida").unlink()
        with self.assertRaisesRegex(p.Recusa, "identidade_indisponivel"):
            a.verificar_offline()
        with self.assertRaisesRegex(p.Recusa, "identidade_indisponivel"):
            a.renovar()

    def test_selecao_explicita_sem_downgrade(self):
        legado = Mock(return_value=True)
        v2 = Mock(side_effect=p.Recusa("bloqueio_terminal"))
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            verificar_por_protocolo(piso=2, legado=legado, v2=v2)
        legado.assert_not_called()
        for piso in (None, 0, True, "2"):
            with self.assertRaisesRegex(p.Recusa, "piso_indisponivel"):
                verificar_por_protocolo(piso=piso, legado=legado, v2=v2)
        legado.assert_not_called()
        self.assertTrue(verificar_por_protocolo(piso=1, legado=legado, v2=v2))
        legado.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "DPAPI nativa somente Windows")
    def test_dpapi_nativa_em_outro_processo(self):
        identidade = IdentidadeInstalacaoLab(self.f.area/"dpapi",
            autoridade=self.f.raiz.autoridade, dispositivo=self.did)
        pub = identidade.provisionar()
        digest = p._digest(pub)
        script = (
            "import sys; from tools.licenciamento_v2.identidade_lab import IdentidadeInstalacaoLab; "
            "i=IdentidadeInstalacaoLab(sys.argv[1],autoridade=sys.argv[2],dispositivo=sys.argv[3]); "
            "print(i.publica(sys.argv[4]).hex())"
        )
        r = subprocess.run([sys.executable, "-B", "-c", script, str(identidade.pasta),
             self.f.raiz.autoridade, self.did, digest], capture_output=True,
             text=True, timeout=30, check=True)
        self.assertEqual(r.stdout.strip(), pub.hex())
        with self.assertRaises(p.Recusa):
            IdentidadeInstalacaoLab(identidade.pasta, autoridade=self.f.raiz.autoridade,
                                    dispositivo=str(uuid4())).publica(digest)
        caminho = identidade.pasta/"identidade-v2.protegida"
        blob = caminho.read_bytes()
        caminho.write_bytes(blob[:-1]+bytes([blob[-1]^1]))
        with self.assertRaises(p.Recusa):
            identidade.publica(digest)

    @unittest.skipIf(os.name == "nt", "controle de plataforma não Windows")
    def test_dpapi_sem_fallback_em_linux(self):
        with self.assertRaisesRegex(p.Recusa, "dpapi_indisponivel"):
            DPAPIUsuario().proteger(b"fixture", b"contexto")


if __name__ == "__main__":
    unittest.main()
