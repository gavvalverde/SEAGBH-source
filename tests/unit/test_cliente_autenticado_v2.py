"""SEG-02E.2b: gate autenticado, registros temporários e âncora volátil."""
from contextlib import closing
from dataclasses import replace
import sqlite3
import unittest
from unittest.mock import Mock

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.autorizacao_v2.protocolo import Recusa as RecusaRegistro
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.cliente_autenticado_lab import ClienteAutenticadoLab
from tests.unit import test_referencia_licenciamento_v2 as fixtures


class ClienteAutenticadoTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ReferenciaTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.ctx = self.f.ctx
        self.a = self.f.f.f.a
        self.reg = RegistroAutoridade(self.f.f.f.area/"e2b-espelho",
            self.f.f.f.area/"e2b-ref", identidade="lab-seg02e2b-"+self.ctx.ativacao)
        with self.f.adaptador.cliente.registro.transacao() as d:
            self.pacote = {k: v.encode("ascii")
                           for k, v in d["licencas"]["cliente"]["pacote"].items()}
        self.c = self.cliente()
        self.c.provisionar()

    def cliente(self, pin=None):
        return ClienteAutenticadoLab(self.reg, self.f.f.f.raiz, pin or self.f.pin,
            self.f.f.identidade(), **{k: getattr(self.ctx, k) for k in
                ("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256")},
            monotono=lambda: self.f.tick)

    def sync(self, cliente=None, consultar=None, obter=None):
        return (cliente or self.c).sincronizar(consultar=consultar or self.f.e.responder,
                                               obter_pacote=obter or (lambda _: self.pacote))

    def estado(self):
        with self.reg.transacao() as d:
            return d["agora"], d["licencas"]["cliente"]

    def renovar(self):
        from dataclasses import asdict
        d = self.a.iniciar(self.ctx.licenca, self.ctx.dispositivo)
        pacote = self.a.responder(d.nonce, self.f.f.assinatura(d))
        self.pacote = asdict(pacote)

    def test_sincroniza_e_revalida_offline_sem_relogio_civil(self):
        ev = self.sync()
        self.assertEqual(ev.valida_ate, self.ctx.agora+p.MAX_OFFLINE)
        self.f.tick += 3600*1_000_000_000
        self.assertEqual(self.c.verificar_offline(), ev)
        agora, s = self.estado()
        self.assertEqual(agora, self.ctx.agora)
        self.assertEqual(s["estado"]["sha256"], self.ctx.estado.sha256)
        self.assertNotIn("pacote", s)

    def test_reinicio_nao_reutiliza_ancora(self):
        self.sync()
        nova = self.cliente()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            nova.verificar_offline()
        self.sync(nova)
        nova.verificar_offline()
        with self.assertRaisesRegex(p.Recusa, "tentativa_substituida"):
            self.c.verificar_offline()

    def test_pin_fixo_no_registro(self):
        self.sync()
        pin = replace(self.f.pin, fim=self.f.pin.fim+1)
        with self.assertRaisesRegex(p.Recusa, "registro_incompativel"):
            self.sync(self.cliente(pin))

    def test_negativa_persiste_sem_pacote_e_apos_reinicio(self):
        self.sync()
        self.a.revogar(self.ctx.licenca)
        obter = Mock(side_effect=AssertionError("não consultar pacote"))
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.sync(obter=obter)
        obter.assert_not_called()
        self.assertTrue(self.estado()[1]["terminal"])
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.sync(self.cliente())
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_negativa_autentica_com_piso_regressivo_persiste(self):
        self.sync()
        self.f.f.f.t += 1
        self.renovar()
        self.sync()
        def consultar(pedido, prova):
            wire = self.f.e.responder(pedido, prova)
            return self.f.alterar_assinado(wire, bloqueio_terminal=True,
                estado=dict(revisao=self.ctx.estado.revisao, sha256=self.ctx.estado.sha256))
        with self.assertRaisesRegex(p.Recusa, "referencia_regressiva_ou_divergente"):
            self.sync(self.cliente(), consultar=consultar)
        self.assertTrue(self.estado()[1]["terminal"])
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.c.verificar_offline()

    def test_regularizacao_sem_publicacao_invalida_ativa(self):
        self.sync()
        prazo = self.a.regularizar(self.ctx.licenca)
        with self.assertRaisesRegex(p.Recusa, "regularizacao_incompativel"):
            self.sync()
        self.assertEqual(self.estado()[1]["regularizar_ate"], prazo)
        self.renovar()
        ev = self.sync()
        self.assertEqual(ev.valida_ate, prazo)
        self.f.tick += (p.MAX_GRACA-1)*1_000_000_000
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.c.verificar_offline()
        self.assertTrue(self.estado()[1]["terminal"])

    def test_regularizacao_nao_some_apos_reinicio(self):
        prazo = self.a.regularizar(self.ctx.licenca)
        with self.assertRaises(p.Recusa):
            self.sync()
        def consultar(pedido, prova):
            return self.f.alterar_assinado(self.f.e.responder(pedido, prova),
                                           regularizar_ate=None)
        with self.assertRaisesRegex(p.Recusa, "regularizacao_regressiva"):
            self.sync(self.cliente(), consultar=consultar)
        self.assertEqual(self.estado()[1]["regularizar_ate"], prazo)

    def test_referencia_nova_persiste_sem_pacote(self):
        self.sync()
        self.f.f.f.t += 1
        self.renovar()
        with self.assertRaisesRegex(p.Recusa, "pacote_incompleto"):
            self.sync(obter=lambda _: {})
        agora, s = self.estado()
        self.assertEqual(agora, self.ctx.agora+1)
        self.assertEqual(s["estado"]["revisao"], self.ctx.estado.revisao+1)
        def consultar(pedido, prova):
            return self.f.alterar_assinado(self.f.e.responder(pedido, prova),
                estado=dict(revisao=self.ctx.estado.revisao, sha256=self.ctx.estado.sha256))
        with self.assertRaisesRegex(p.Recusa, "referencia_regressiva_ou_divergente"):
            self.sync(self.cliente(), consultar=consultar)

    def test_tempo_assinado_nao_regride_apos_reinicio(self):
        self.f.f.f.t += 1
        self.sync()
        def consultar(pedido, prova):
            return self.f.alterar_assinado(self.f.e.responder(pedido, prova),
                agora=self.ctx.agora, expira_em=self.ctx.agora+30)
        with self.assertRaisesRegex(p.Recusa, "tempo_autoritativo_regressivo"):
            self.sync(self.cliente(), consultar=consultar)

    def test_expiracao_pelo_limite_superior(self):
        self.sync()
        self.f.tick += (p.MAX_OFFLINE-1)*1_000_000_000
        with self.assertRaisesRegex(p.Recusa, "ancora_expirada"):
            self.c.verificar_offline()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_pacote_futuro_recusado_no_limite_inferior(self):
        self.f.f.f.t += 2
        self.renovar()
        def consultar(pedido, prova):
            return self.f.alterar_assinado(self.f.e.responder(pedido, prova),
                agora=self.ctx.agora+1, expira_em=self.ctx.agora+31)
        with self.assertRaisesRegex(p.Recusa, "chave_fora_da_validade"):
            self.sync(consultar=consultar)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_vigencia_comercial_vence_antes_da_ancora(self):
        # Ajuste administrativo sintético antes de renovar o pacote.
        with self.a.registro.transacao(gravar=True) as d:
            l = d["licencas"][self.ctx.licenca]
            l["plano"], l["fim"] = "anual", self.ctx.agora+5
        self.renovar()
        ev = self.sync()
        self.assertEqual(ev.valida_ate, self.ctx.agora+5)
        self.f.tick += 4*1_000_000_000
        with self.assertRaises(p.Recusa):
            self.c.verificar_offline()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_referencia_expira_apos_commit_antes_de_liberar(self):
        original = self.reg._confirmar_referencia
        n = 0
        def lento(db):
            nonlocal n
            original(db)
            n += 1
            if n == 3:
                self.f.tick += 29*1_000_000_000
        self.reg._confirmar_referencia = lento
        try:
            with self.assertRaisesRegex(p.Recusa, "vigencia_invalida"):
                self.sync()
        finally:
            self.reg._confirmar_referencia = original
        self.assertEqual(n, 3)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_referencia_expira_durante_obtencao_pacote(self):
        def obter(_):
            self.f.tick += 29*1_000_000_000
            return self.pacote
        with self.assertRaisesRegex(p.Recusa, "referencia_expirada"):
            self.sync(obter=obter)
        self.assertEqual(self.estado()[0], self.ctx.agora)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_falha_transporte_ou_pacote_sem_fallback(self):
        self.sync()
        with self.assertRaisesRegex(OSError, "transporte"):
            self.sync(consultar=Mock(side_effect=OSError("transporte")))
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()
        self.sync()
        with self.assertRaisesRegex(OSError, "pacote"):
            self.sync(obter=Mock(side_effect=OSError("pacote")))
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_falha_commit_inicial_bloqueia_sessao_em_memoria(self):
        self.sync()
        original = self.reg._confirmar_referencia
        def falha(db):
            raise RuntimeError("interrupcao")
        self.reg._confirmar_referencia = falha
        consultar = Mock()
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao"):
                self.sync(consultar=consultar)
        finally:
            self.reg._confirmar_referencia = original
        consultar.assert_not_called()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()

    def test_falha_commit_negativa_reconciliada(self):
        self.sync()
        self.a.revogar(self.ctx.licenca)
        original = self.reg._confirmar_referencia
        def consultar(pedido, prova):
            wire = self.f.e.responder(pedido, prova)
            def falha(db):
                original(db)
                raise RuntimeError("interrupcao")
            self.reg._confirmar_referencia = falha
            return wire
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao"):
                self.sync(consultar=consultar)
        finally:
            self.reg._confirmar_referencia = original
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.sync(self.cliente())
        self.reg.reconciliar()
        self.assertTrue(self.estado()[1]["terminal"])

    def test_restauracao_espelho_nao_remove_piso(self):
        self.sync()
        caminho = self.reg.pasta/"autoridade-lab.sqlite3"
        copia = self.f.f.f.area/"backup-e2b.sqlite3"
        with closing(sqlite3.connect(caminho)) as a, closing(sqlite3.connect(copia)) as b:
            a.backup(b)
        self.a.revogar(self.ctx.licenca)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.sync()
        caminho.write_bytes(copia.read_bytes())
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.sync(self.cliente())
        self.reg.reconciliar()
        self.assertTrue(self.estado()[1]["terminal"])

    def test_chave_perdida_nao_autoriza_offline(self):
        self.sync()
        (self.f.f.id.pasta/"identidade-v2.protegida").unlink()
        with self.assertRaisesRegex(p.Recusa, "identidade_indisponivel"):
            self.c.verificar_offline()

    def test_negativa_de_tentativa_substituida_bloqueia_a_nova(self):
        outro = self.cliente()
        def consultar(pedido, prova):
            wire = self.f.e.responder(pedido, prova)
            self.sync(outro)
            return self.f.alterar_assinado(wire, bloqueio_terminal=True)
        with self.assertRaisesRegex(p.Recusa, "tentativa_substituida"):
            self.sync(consultar=consultar)
        self.assertTrue(self.estado()[1]["terminal"])
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            outro.verificar_offline()

    def test_concorrencia_substitui_tentativa_antiga(self):
        outro = self.cliente()
        def consultar(pedido, prova):
            wire = self.f.e.responder(pedido, prova)
            self.sync(outro)
            return wire
        with self.assertRaisesRegex(p.Recusa, "tentativa_substituida"):
            self.sync(consultar=consultar)
        outro.verificar_offline()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.c.verificar_offline()


if __name__ == "__main__":
    unittest.main()
