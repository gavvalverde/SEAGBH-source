"""E.1: integração de duas autoridades sintéticas em áreas descartáveis."""
from contextlib import closing
from dataclasses import asdict
import sqlite3
import unittest
from unittest.mock import Mock
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.autorizacao_v2.protocolo import Recusa as RecusaRegistro
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.autoridade_lab import AutoridadeLicenciamentoLab
from tools.licenciamento_v2.migracao_lab import MigracaoLicenciamentoLab
from tools.reconciliacao.fixtures import AGORA
from tests.unit import test_autoridade_lab as fixtures


class MigracaoTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AutoridadeLabTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.t = AGORA
        aid, kid = str(uuid4()), str(uuid4())
        raiz = Ed25519PrivateKey.generate()
        self.raiz = p.Raiz(aid, kid, raiz.public_key().public_bytes_raw())
        self.chaves = {papel: (str(uuid4()), Ed25519PrivateKey.generate())
                       for papel in p.TIPOS[1:]}
        self.reg = RegistroAutoridade(self.f.raiz/"destino", self.f.raiz/"destino-ref",
                                      identidade="lab-seg02c-"+aid)
        self.a = AutoridadeLicenciamentoLab(self.reg, self.raiz,
                        assinar=self.assinar, relogio=lambda: self.t)
        doc = dict(v=2, tipo="confianca", autoridade=aid, kid=kid,
                   emitida_em=self.t, expira_em=self.t+864000, revisao=1,
                   chaves=[dict(kid=k, papel=papel, publica=c.public_key().public_bytes_raw().hex(),
                                inicio=self.t, fim=self.t+864000)
                           for papel, (k, c) in self.chaves.items()])
        corpo = p._canonico(doc)
        self.a.provisionar(b"EQ2."+p._b64(corpo)+b"."+p._b64(
            raiz.sign(b"Equipalvo/v2/confianca\0"+corpo)))
        self.m = MigracaoLicenciamentoLab(self.f.autoridade, self.a)
        self.chave = Ed25519PrivateKey.generate()
        self.args = dict(lid="lab-a", instalacao="lab-instalacao", empresa=str(uuid4()),
                         licenca=str(uuid4()), dispositivo=str(uuid4()),
                         publica=self.chave.public_key().public_bytes_raw())
        self.legado = Mock(return_value="legado")
        self.v2 = Mock(return_value="v2")

    def assinar(self, papel, kid, mensagem):
        k, c = self.chaves[papel]
        self.assertEqual(k, kid)
        return c.sign(mensagem)

    def consumir(self):
        # A decisão é commitada na autoridade B.3 antes da resposta, inclusive
        # se o cliente perder a resposta. Não há recibo forjável na ponte.
        pedido = self.f.pedido()
        resp = self.f.responder(pedido)
        self.assertIsNotNone(resp.aprovacao)
        return pedido, resp

    def migrar(self, **mudancas):
        return self.m.migrar(**(self.args | mudancas))

    def verificar(self):
        return self.m.verificar(lid=self.args["lid"], instalacao=self.args["instalacao"],
                                legado_verificar=self.legado, v2_verificar=self.v2)

    def test_piso_um_explicito_e_sem_migracao(self):
        self.assertEqual(self.verificar(), "legado")
        self.v2.assert_not_called()
        with self.assertRaisesRegex(p.Recusa, "migracao_nao_autorizada"):
            self.migrar()

    def test_piso_dois_antes_do_cadastro_bloqueia_legado(self):
        self.consumir()
        with self.assertRaisesRegex(p.Recusa, "migracao_pendente"):
            self.verificar()
        self.legado.assert_not_called()
        self.v2.assert_not_called()

    def test_migracao_repetida_e_direitos_exatos(self):
        self.consumir()
        v = self.migrar()
        self.assertEqual(v, self.migrar())
        self.assertEqual(self.verificar(), "v2")
        self.v2.assert_called_once_with(v)
        self.legado.assert_not_called()
        with self.f.registro.transacao() as o, self.reg.transacao() as d:
            f = o["licencas"]["lab-a"]["fatos"]
            l = d["licencas"][v.licenca]
            self.assertEqual([l[k] for k in ("plano", "inicio", "fim", "direitos")],
                             [f[k] for k in ("plano", "inicio", "fim", "direitos")])
            self.assertEqual(l["limite"], 1)
            self.assertIsNone(l["dispositivos"][v.dispositivo]["ativacao"])
            self.assertEqual(len(d["licencas"]), 1)
        desafio = self.a.iniciar(v.licenca, v.dispositivo)
        pacote = self.a.responder(desafio.nonce, self.chave.sign(desafio.mensagem))
        ref = self.a.referencia(v.licenca, v.dispositivo)
        ev = p.verificar_conjunto(raiz=self.raiz, contexto=ref, **asdict(pacote))
        self.assertEqual(ev.limite_dispositivos, 1)
        self.assertEqual(ev.plano, "anual")

    def test_conflito_de_destino_nao_cria_segunda_licenca(self):
        self.consumir()
        self.migrar()
        with self.assertRaisesRegex(p.Recusa, "migracao_conflitante"):
            self.migrar(licenca=str(uuid4()))
        with self.assertRaisesRegex(p.Recusa, "migracao_conflitante"):
            self.migrar(publica=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        with self.reg.transacao() as d:
            self.assertEqual(len(d["licencas"]), 1)

    def test_instalacao_divergente(self):
        self.consumir()
        with self.assertRaisesRegex(p.Recusa, "instalacao_divergente"):
            self.migrar(instalacao="lab-outra")

    def test_revogacao_origem_precede_verificacao(self):
        self.consumir()
        self.migrar()
        self.f.autoridade.revogar("lab-a", estado_remoto="revogada",
                                  revisao_remota=2, agora=self.t)
        for fn in (self.verificar, self.migrar):
            with self.assertRaisesRegex(p.Recusa, "origem_bloqueada"):
                fn()
        self.legado.assert_not_called()
        self.v2.assert_not_called()

    def test_negativa_destino_precede_verificacao(self):
        self.consumir()
        v = self.migrar()
        self.a.revogar(v.licenca)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.verificar()
        self.v2.assert_not_called()

    def test_falha_antes_commit_destino_permite_repetir(self):
        self.consumir()
        original = self.reg._confirmar_referencia
        def falha(db):
            raise RuntimeError("interrupcao")
        self.reg._confirmar_referencia = falha
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao"):
                self.migrar()
        finally:
            self.reg._confirmar_referencia = original
        with self.assertRaisesRegex(p.Recusa, "migracao_pendente"):
            self.verificar()
        self.migrar()
        self.assertEqual(self.verificar(), "v2")

    def test_falha_apos_commit_reconcilia_sem_duplicar(self):
        self.consumir()
        original = self.reg._confirmar_referencia
        def falha(db):
            original(db)
            raise RuntimeError("interrupcao")
        self.reg._confirmar_referencia = falha
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao"):
                self.migrar()
        finally:
            self.reg._confirmar_referencia = original
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.verificar()
        self.reg.reconciliar()
        self.migrar()
        with self.reg.transacao() as d:
            self.assertEqual(len(d["licencas"]), 1)

    def test_backup_integral_origem_nao_rebaixa_se_destino_preservado(self):
        backups = []
        for i, pasta in enumerate((self.f.registro.pasta, self.f.registro.referencia)):
            caminho = pasta/"autoridade-lab.sqlite3"
            copia = self.f.raiz/f"origem-{i}.sqlite3"
            with closing(sqlite3.connect(caminho)) as a, closing(sqlite3.connect(copia)) as b:
                a.backup(b)
            backups.append((caminho, copia))
        self.consumir()
        self.migrar()
        for caminho, copia in backups:
            caminho.write_bytes(copia.read_bytes())
        with self.assertRaisesRegex(p.Recusa, "piso_regressivo"):
            self.verificar()
        self.legado.assert_not_called()

    def test_backup_integral_destino_nao_recria_licenca_confirmada(self):
        backups = []
        for i, pasta in enumerate((self.reg.pasta, self.reg.referencia)):
            caminho = pasta/"autoridade-lab.sqlite3"
            copia = self.f.raiz/f"destino-{i}.sqlite3"
            with closing(sqlite3.connect(caminho)) as a, closing(sqlite3.connect(copia)) as b:
                a.backup(b)
            backups.append((caminho, copia))
        self.consumir()
        self.migrar()
        for caminho, copia in backups:
            caminho.write_bytes(copia.read_bytes())
        with self.assertRaisesRegex(p.Recusa, "migracao_conflitante"):
            self.migrar(licenca=str(uuid4()))
        with self.assertRaisesRegex(p.Recusa, "destino_perdido"):
            self.migrar()
        with self.assertRaisesRegex(p.Recusa, "migracao_pendente"):
            self.verificar()
        self.legado.assert_not_called()
        self.v2.assert_not_called()

    def test_origem_ausente_sem_fallback(self):
        self.consumir()
        self.migrar()
        (self.f.registro.pasta/"autoridade-lab.sqlite3").unlink()
        with self.assertRaisesRegex(RecusaRegistro, "registro_indisponivel"):
            self.verificar()
        self.legado.assert_not_called()

    def test_recuperacao_tardia_requer_revisao(self):
        self.consumir()
        self.t += 86400
        with self.assertRaisesRegex(p.Recusa, "origem_desatualizada"):
            self.migrar()
        with self.assertRaisesRegex(p.Recusa, "migracao_pendente"):
            self.verificar()
        self.legado.assert_not_called()

    def test_v2_recusado_nao_rebaixa(self):
        self.consumir()
        self.migrar()
        self.v2.side_effect = p.Recusa("recusa_v2")
        with self.assertRaisesRegex(p.Recusa, "recusa_v2"):
            self.verificar()
        self.legado.assert_not_called()


if __name__ == "__main__":
    unittest.main()
