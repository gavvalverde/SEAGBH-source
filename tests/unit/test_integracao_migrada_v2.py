"""Homologação sintética E.3a: aprovação B.3 até decisão autenticada E.2b."""
from contextlib import closing
from dataclasses import replace
import sqlite3
import unittest
from unittest.mock import Mock
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.autorizacao_v2.protocolo import Recusa as RecusaRegistro
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.cliente_autenticado_lab import ClienteAutenticadoLab
from tools.licenciamento_v2.identidade_lab import IdentidadeInstalacaoLab
from tools.licenciamento_v2.integracao_migrada_lab import IntegracaoMigradaLab
from tools.licenciamento_v2.referencia_lab import ChaveReferencia, EmissorReferenciaLab
from tests.unit import test_migracao_licenciamento_v2 as fixtures
from tests.unit.test_identidade_licenciamento_v2 import ProtetorFixture


class IntegracaoMigradaTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.MigracaoTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.a = self.f.a
        self.protetor = ProtetorFixture()
        self.id = self.identidade()
        self.pub = self.id.provisionar()
        self.chave_ref = Ed25519PrivateKey.generate()
        self.pin = ChaveReferencia(self.f.raiz.autoridade, str(uuid4()),
            self.chave_ref.public_key().public_bytes_raw(), self.f.t-1, self.f.t+864000)
        self.emissor = EmissorReferenciaLab(self.a, self.pin,
            assinar=lambda kid, msg: self.chave_ref.sign(msg))
        self.tick = 1_000_000_000

    def identidade(self, pasta=None):
        return IdentidadeInstalacaoLab(pasta or self.f.f.raiz/"identidade-integrada",
            autoridade=self.f.raiz.autoridade, dispositivo=self.f.args["dispositivo"],
            protetor=self.protetor)

    def migrar(self):
        pedido, resp = self.f.consumir()
        # Verifica também o adaptador e o piso persistente B.2; o registro
        # autoritativo B.3 é a fonte independente usada pela ponte E.1.
        pedido.autorizar(checkpoint=resp.checkpoint, aprovacao=resp.aprovacao,
                        snapshot=self.f.f.s, agora=self.f.t)
        self.v = self.f.migrar(publica=self.pub)
        self.i = IntegracaoMigradaLab(self.f.m, self.emissor, lid=self.f.args["lid"],
                    instalacao=self.f.args["instalacao"], vinculo=self.v)
        return self.v

    def ativar(self):
        self.migrar()
        self.ctx = self.i.ativar(self.id)
        self.reg = RegistroAutoridade(self.f.f.raiz/"integrado-espelho",
            self.f.f.raiz/"integrado-ref", identidade="lab-seg02e2b-"+self.ctx.ativacao)
        self.c = self.cliente()
        self.c.provisionar()

    def cliente(self, identidade=None):
        return ClienteAutenticadoLab(self.reg, self.f.raiz, self.pin,
            identidade or self.identidade(), **{k: getattr(self.ctx, k) for k in
                ("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256")},
            monotono=lambda: self.tick)

    def revogar_origem(self, estado="revogada"):
        self.f.f.autoridade.revogar(self.f.args["lid"], estado_remoto=estado,
                                     revisao_remota=2, agora=self.f.t)

    def estado_cliente(self):
        with self.reg.transacao() as d:
            return d["licencas"]["cliente"]

    def estado_destino(self):
        with self.f.reg.transacao() as d:
            return d["licencas"][self.v.licenca]

    def test_fluxo_ponta_a_ponta_renova_mesma_vaga_e_preserva_direitos(self):
        self.ativar()
        ev = self.i.sincronizar(self.c)
        self.assertEqual(ev.ativacao, self.ctx.ativacao)
        self.assertEqual(ev.plano, "anual")
        self.assertEqual(ev.direitos, ("equipalvo:uso",))
        self.assertEqual(ev.limite_dispositivos, 1)
        self.assertEqual(ev.valida_ate, self.f.t+p.MAX_OFFLINE)
        self.tick += 3600*1_000_000_000
        self.assertEqual(self.i.verificar_offline(self.c), ev)
        self.f.t += 3600
        novo = self.i.sincronizar(self.c)
        self.assertEqual(novo.ativacao, ev.ativacao)
        self.assertEqual(novo.revisao_estado, ev.revisao_estado+1)
        self.assertEqual(len(self.estado_destino()["dispositivos"]), 1)
        self.assertEqual(self.f.f.autoridade._registro.identidade, "lab-autoridade")

    def test_revogacao_origem_antes_de_ativar_persiste_destino(self):
        self.migrar()
        self.revogar_origem()
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.ativar(self.id)
        self.assertTrue(self.estado_destino()["terminal"])
        self.assertIsNone(self.estado_destino()["dispositivos"][self.v.dispositivo]["ativacao"])

    def test_revogacao_origem_entregue_sem_assinador_comercial(self):
        self.ativar()
        self.i.sincronizar(self.c)
        self.revogar_origem()
        self.a.assinar = Mock(side_effect=AssertionError("assinador comercial"))
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        self.a.assinar.assert_not_called()
        self.assertTrue(self.estado_destino()["terminal"])
        self.assertTrue(self.estado_cliente()["terminal"])
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.cliente())
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)

    def test_exclusao_origem_e_propagacao_idempotente(self):
        self.ativar()
        self.i.sincronizar(self.c)
        self.revogar_origem("excluida")
        for delta in (0, 60):
            self.f.t += delta
            with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
                self.i.sincronizar(self.c)
            self.assertEqual(self.estado_destino()["revogada_em"], self.f.t-delta)
            self.assertTrue(self.estado_cliente()["terminal"])

    def test_revogacao_destino_independe_da_origem_ativa(self):
        self.ativar()
        self.i.sincronizar(self.c)
        self.a.revogar(self.v.licenca)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        self.assertTrue(self.estado_cliente()["terminal"])

    def test_regularizacao_destino_com_renovacao(self):
        self.ativar()
        self.i.sincronizar(self.c)
        prazo = self.a.regularizar(self.v.licenca)
        ev = self.i.sincronizar(self.c)
        self.assertEqual((ev.situacao, ev.valida_ate), ("regularizacao", prazo))
        self.tick += (p.MAX_GRACA-1)*1_000_000_000
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.verificar_offline(self.c)
        self.assertTrue(self.estado_cliente()["terminal"])

    def test_regularizacao_sem_assinador_persiste_prazo(self):
        self.ativar()
        self.i.sincronizar(self.c)
        prazo = self.a.regularizar(self.v.licenca)
        self.a.assinar = Mock(side_effect=p.Recusa("custodia_indisponivel"))
        with self.assertRaisesRegex(p.Recusa, "custodia_indisponivel"):
            self.i.sincronizar(self.c)
        self.assertEqual(self.estado_cliente()["regularizar_ate"], prazo)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)

    def test_revogacao_origem_sem_comunicacao_limite_explicito(self):
        self.ativar()
        ev = self.i.sincronizar(self.c)
        self.revogar_origem()
        # Controle negativo: offline não conhece uma revogação ainda não
        # recebida. A evidência prévia não ganha validade adicional.
        self.tick += 60*1_000_000_000
        self.assertEqual(self.i.verificar_offline(self.c), ev)
        self.tick += p.MAX_OFFLINE*1_000_000_000
        with self.assertRaisesRegex(p.Recusa, "ancora_expirada"):
            self.i.verificar_offline(self.c)

    def test_origem_ausente_invalida_autorizacao_anterior(self):
        self.ativar()
        self.i.sincronizar(self.c)
        (self.f.f.registro.pasta/"autoridade-lab.sqlite3").unlink()
        with self.assertRaisesRegex(RecusaRegistro, "registro_indisponivel"):
            self.i.sincronizar(self.c)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)

    def test_propagacao_interrompida_antes_commit_recusa_e_reconsulta(self):
        self.ativar()
        self.i.sincronizar(self.c)
        self.revogar_origem()
        original = self.f.reg._confirmar_referencia
        def falha(db):
            raise RuntimeError("interrupcao")
        self.f.reg._confirmar_referencia = falha
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao"):
                self.i.sincronizar(self.c)
        finally:
            self.f.reg._confirmar_referencia = original
        self.assertFalse(self.estado_destino()["terminal"])
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        self.assertTrue(self.estado_destino()["terminal"])
        self.assertTrue(self.estado_cliente()["terminal"])

    def test_falha_assinador_referencia_nao_desfaz_propagacao(self):
        self.ativar()
        self.i.sincronizar(self.c)
        self.revogar_origem()
        original = self.emissor.assinar
        self.emissor.assinar = Mock(side_effect=p.Recusa("referencia_indisponivel"))
        try:
            with self.assertRaisesRegex(p.Recusa, "referencia_indisponivel"):
                self.i.sincronizar(self.c)
        finally:
            self.emissor.assinar = original
        self.assertTrue(self.estado_destino()["terminal"])
        self.assertFalse(self.estado_cliente()["terminal"])
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        self.assertTrue(self.estado_cliente()["terminal"])

    def test_api_isolada_nao_substitui_fronteira_integrada(self):
        self.ativar()
        self.i.sincronizar(self.c)
        self.revogar_origem()
        # Controle negativo: C.2 isolada ainda não observou a origem.
        self.assertFalse(self.a.referencia(self.v.licenca,
                                         self.v.dispositivo).bloqueio_terminal)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        self.assertTrue(self.a.referencia(self.v.licenca,
                                        self.v.dispositivo).bloqueio_terminal)

    def test_propagacao_interrompida_apos_commit_e_recuperada(self):
        self.ativar()
        self.i.sincronizar(self.c)
        self.revogar_origem()
        original = self.f.reg._confirmar_referencia
        def falha(db):
            original(db)
            raise RuntimeError("interrupcao")
        self.f.reg._confirmar_referencia = falha
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao"):
                self.i.sincronizar(self.c)
        finally:
            self.f.reg._confirmar_referencia = original
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.i.sincronizar(self.c)
        self.f.reg.reconciliar()
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        self.assertTrue(self.estado_destino()["terminal"])
        self.assertTrue(self.estado_cliente()["terminal"])

    def test_origem_restaurada_nao_reabre_destino_revogado(self):
        self.ativar()
        self.i.sincronizar(self.c)
        backups = []
        for i, pasta in enumerate((self.f.f.registro.pasta, self.f.f.registro.referencia)):
            caminho = pasta/"autoridade-lab.sqlite3"
            copia = self.f.f.raiz/f"integracao-origem-{i}.sqlite3"
            with closing(sqlite3.connect(caminho)) as a, closing(sqlite3.connect(copia)) as b:
                a.backup(b)
            backups.append((caminho, copia))
        self.revogar_origem()
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        for caminho, copia in backups:
            caminho.write_bytes(copia.read_bytes())
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.cliente())
        self.assertTrue(self.estado_destino()["terminal"])

    def test_identidade_substituida_nao_renova_nem_ativa(self):
        self.ativar()
        self.i.sincronizar(self.c)
        outra = self.identidade(self.f.f.raiz/"outra-identidade")
        outra.provisionar()
        with self.assertRaisesRegex(p.Recusa, "identidade_divergente"):
            self.i.ativar(outra)
        with self.assertRaisesRegex(p.Recusa, "identidade_divergente"):
            self.i.sincronizar(self.cliente(outra))
        with self.assertRaisesRegex(p.Recusa, "tentativa_substituida"):
            self.i.verificar_offline(self.c)

    def test_mapa_conflitante_impede_ativacao(self):
        self.migrar()
        vinculo = replace(self.v, empresa=str(uuid4()))
        i = IntegracaoMigradaLab(self.f.m, self.emissor, lid=self.f.args["lid"],
                    instalacao=self.f.args["instalacao"], vinculo=vinculo)
        with self.assertRaisesRegex(p.Recusa, "vinculo_divergente"):
            i.ativar(self.id)
        self.assertIsNone(self.estado_destino()["dispositivos"][self.v.dispositivo]["ativacao"])

    def test_migracao_nao_confirmada_impede_ativacao(self):
        self.migrar()
        with self.f.f.registro.transacao(gravar=True) as o:
            o["decisoes"]["lab-decisao-a"]["destino_confirmado"] = False
        with self.assertRaisesRegex(p.Recusa, "migracao_pendente"):
            self.i.ativar(self.id)
        self.assertIsNone(self.estado_destino()["dispositivos"][self.v.dispositivo]["ativacao"])



    def test_limite_documentado_relogio_autoritativo_congelado(self):
        """Controle negativo: monotonicidade não comprova avanço do UTC remoto."""
        self.ativar()
        ev = self.i.sincronizar(self.c)
        # O tempo decorrido local extingue a evidência da tentativa anterior.
        self.tick += p.MAX_OFFLINE*1_000_000_000
        with self.assertRaisesRegex(p.Recusa, "ancora_expirada"):
            self.i.verificar_offline(self.c)
        # A fixture mantém intencionalmente o relógio remoto congelado.
        # Nova resposta autêntica ainda tem o mesmo segundo e uma revisão nova.
        novo = self.i.sincronizar(self.c)
        self.assertEqual(novo.valida_ate, ev.valida_ate)
        self.assertEqual(novo.revisao_estado, ev.revisao_estado+1)
        self.assertEqual(self.i.verificar_offline(self.c), novo)

    def test_limite_documentado_rollback_coordenado(self):
        """Controle negativo, não garantia de segurança: sem checkpoint externo."""
        self.ativar()
        ev = self.i.sincronizar(self.c)
        backups = []
        for i, reg in enumerate((self.f.f.registro, self.f.reg, self.reg)):
            for j, pasta in enumerate((reg.pasta, reg.referencia)):
                caminho = pasta/"autoridade-lab.sqlite3"
                copia = self.f.f.raiz/f"controle-coordenado-{i}-{j}.sqlite3"
                with closing(sqlite3.connect(caminho)) as a, closing(sqlite3.connect(copia)) as b:
                    a.backup(b)
                backups.append((caminho, copia))
        self.revogar_origem()
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.i.sincronizar(self.c)
        self.assertTrue(self.estado_destino()["terminal"])
        self.assertTrue(self.estado_cliente()["terminal"])
        # Exclusivamente bancos sintéticos descartáveis. A referência local
        # também foi restaurada; nenhum terceiro independente retém o bloqueio.
        for caminho, copia in backups:
            caminho.write_bytes(copia.read_bytes())
        novo = self.cliente()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(novo)
        self.assertFalse(self.estado_destino()["terminal"])
        self.assertFalse(self.estado_cliente()["terminal"])
        recuperada = self.i.sincronizar(novo)
        self.assertEqual(recuperada.ativacao, ev.ativacao)
        self.assertEqual(recuperada.revisao_estado, ev.revisao_estado+1)

    def test_perda_resposta_integrada_exige_nova_consulta_sem_nova_vaga(self):
        self.ativar()
        ev = self.i.sincronizar(self.c)
        original = self.c.sincronizar
        def perder(*, consultar, obter_pacote):
            def transporte(pedido, prova):
                # Perda no transporte DEPOIS de a consulta integrada retornar:
                # o lock da origem e os commits do destino já terminaram.
                consultar(pedido, prova)
                raise OSError("resposta perdida")
            return original(consultar=transporte, obter_pacote=obter_pacote)
        self.c.sincronizar = perder
        try:
            with self.assertRaisesRegex(OSError, "resposta perdida"):
                self.i.sincronizar(self.c)
        finally:
            self.c.sincronizar = original
        self.assertEqual(self.estado_cliente()["estado"]["revisao"], ev.revisao_estado)
        ds = self.estado_destino()["dispositivos"][self.v.dispositivo]
        self.assertEqual(ds["revisao"], ev.revisao_estado+1)
        self.assertEqual(ds["ativacao"], ev.ativacao)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)
        novo = self.i.sincronizar(self.c)
        self.assertEqual(novo.ativacao, ev.ativacao)
        self.assertEqual(novo.revisao_estado, ev.revisao_estado+2)
        self.assertEqual(len(self.estado_destino()["dispositivos"]), 1)

    def test_oserror_dentro_lock_origem_recusa_e_preserva_vaga(self):
        """Contrato atual: _abrir traduz OSError do corpo da transação."""
        self.ativar()
        ev = self.i.sincronizar(self.c)
        original = self.emissor.responder
        def perder(pedido, prova):
            original(pedido, prova)
            raise OSError("falha interna simulada")
        self.emissor.responder = perder
        try:
            with self.assertRaisesRegex(RecusaRegistro, "^registro_indisponivel$"):
                self.i.sincronizar(self.c)
        finally:
            self.emissor.responder = original
        self.assertEqual(self.estado_cliente()["estado"]["revisao"], ev.revisao_estado)
        ds = self.estado_destino()["dispositivos"][self.v.dispositivo]
        self.assertEqual(ds["revisao"], ev.revisao_estado+1)
        self.assertEqual(ds["ativacao"], ev.ativacao)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)
        novo = self.i.sincronizar(self.c)
        self.assertEqual(novo.ativacao, ev.ativacao)
        self.assertEqual(novo.revisao_estado, ev.revisao_estado+2)
        self.assertEqual(len(self.estado_destino()["dispositivos"]), 1)

    def test_referencia_adulterada_integrada_nao_reutiliza_autorizacao(self):
        self.ativar()
        ev = self.i.sincronizar(self.c)
        original = self.emissor.responder
        def adulterar(pedido, prova):
            prefixo, corpo, sig = original(pedido, prova).split(b".")
            bruto = bytearray(p._decodificar(sig))
            bruto[0] ^= 1
            return b".".join((prefixo, corpo, p._b64(bytes(bruto))))
        self.emissor.responder = adulterar
        try:
            with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
                self.i.sincronizar(self.c)
        finally:
            self.emissor.responder = original
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.i.verificar_offline(self.c)
        self.assertEqual(self.estado_cliente()["estado"]["revisao"], ev.revisao_estado)
        novo = self.i.sincronizar(self.c)
        self.assertEqual(novo.revisao_estado, ev.revisao_estado+2)
        self.assertEqual(novo.ativacao, ev.ativacao)


if __name__ == "__main__":
    unittest.main()
