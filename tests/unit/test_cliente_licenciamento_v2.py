"""Cliente v2 isolado, fixtures da autoridade com chaves efêmeras."""
from contextlib import closing
from dataclasses import asdict, replace
import sqlite3
import unittest

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.autorizacao_v2.protocolo import Recusa as RecusaRegistro
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.cliente_lab import ClienteLicenciamentoLab
from tests.unit import test_autoridade_licenciamento_v2 as fixtures


class ClienteTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AutoridadeTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.did, self.chave = self.f.dispositivo()
        self.pacote = self.f.a.responder(*self.f.pedido(self.did, self.chave))
        self.ctx = self.referencia()
        self.registro = RegistroAutoridade(self.f.area/"cliente-espelho",
                                           self.f.area/"cliente-referencia",
                                           identidade="lab-seg02d-"+self.ctx.ativacao)
        self.c = self.cliente()
        self.c.provisionar()

    def cliente(self, **alteracoes):
        v = {k: getattr(self.ctx, k) for k in
             ("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256")}
        v.update(alteracoes)
        return ClienteLicenciamentoLab(self.registro, self.f.raiz,
                                       relogio=lambda: self.f.t, **v)

    def referencia(self):
        return self.f.a.referencia(self.f.licenca, self.did)

    def sincronizar(self, pacote=None, ctx=None, cliente=None):
        return (cliente or self.c).sincronizar(referencia=ctx or self.referencia(),
                                             **asdict(pacote or self.pacote))

    def test_bootstrap_exige_referencia_e_pacote(self):
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            self.c.verificar_offline()
        ev = self.sincronizar()
        self.assertEqual(ev.valida_ate, self.f.t+259200)
        self.assertEqual(self.cliente().verificar_offline(), ev)

    def test_expiracao_persiste_piso_ate_em_recusa(self):
        ev = self.sincronizar()
        self.f.t = ev.valida_ate - 1
        self.c.verificar_offline()
        self.f.t += 1
        with self.assertRaisesRegex(p.Recusa, "estado_expirado|vigencia_invalida"):
            self.c.verificar_offline()
        self.f.t -= 1
        with self.assertRaisesRegex(p.Recusa, "relogio_regressivo"):
            self.cliente().verificar_offline()
        self.f.t += 1
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            self.c.verificar_offline()

    def test_referencia_nova_com_pacote_incompleto_invalida_cache(self):
        self.sincronizar()
        self.f.t += 1
        novo = self.f.a.responder(*self.f.pedido(self.did, self.chave))
        ref = self.referencia()
        with self.assertRaises(p.Recusa):
            self.c.sincronizar(referencia=ref, confianca=novo.confianca)
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            self.cliente().verificar_offline()
        with self.assertRaisesRegex(p.Recusa, "referencia_regressiva_ou_divergente"):
            self.sincronizar(ctx=replace(self.ctx, agora=self.f.t))
        self.sincronizar(novo, ref)

    def test_mesma_revisao_digest_diferente(self):
        self.sincronizar()
        conflito = replace(self.ctx, estado=p.Piso(self.ctx.estado.revisao, "a"*64))
        with self.assertRaisesRegex(p.Recusa, "referencia_regressiva_ou_divergente"):
            self.sincronizar(ctx=conflito)
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            self.c.verificar_offline()

    def test_negativa_sem_autorizacao_persiste(self):
        self.sincronizar()
        self.f.a.revogar(self.f.licenca)
        est = self.f.a.publicar_estado(self.f.licenca, self.did)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.c.sincronizar(referencia=self.referencia(), confianca=self.pacote.confianca, estado=est)
        self.f.t += p.MAX_OFFLINE
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.cliente().verificar_offline()

    def test_terminal_autoritativo_sem_assinador(self):
        self.sincronizar()
        self.f.a.revogar(self.f.licenca)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.c.sincronizar(referencia=self.referencia())
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.cliente().verificar_offline()

    def test_regularizacao_sem_autorizacao_e_prazo_persistido(self):
        self.sincronizar()
        self.f.t += 100
        prazo = self.f.a.regularizar(self.f.licenca)
        est = self.f.a.publicar_estado(self.f.licenca, self.did)
        with self.assertRaises(p.Recusa):
            self.c.sincronizar(referencia=self.referencia(), confianca=self.pacote.confianca, estado=est)
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            self.cliente().verificar_offline()
        novo = self.f.a.responder(*self.f.pedido(self.did, self.chave))
        self.assertEqual(self.sincronizar(novo).valida_ate, prazo)
        self.f.t = prazo - 1
        self.c.verificar_offline()
        self.f.t = prazo
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.c.verificar_offline()
        self.f.t += 1
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.cliente().verificar_offline()

    def test_referencia_velha_mesmo_assinada_recusa(self):
        self.sincronizar()
        self.f.t += 1
        with self.assertRaisesRegex(p.Recusa, "referencia_sem_frescor"):
            self.sincronizar(ctx=self.ctx)

    def test_rotacao_sem_novo_pacote_bloqueia_cache(self):
        self.sincronizar()
        novas = self.f.novas_chaves()
        self.f.t += 1
        manifesto = self.f.manifesto(novas, 2)
        self.f.a.rotacionar(manifesto)
        self.f.chaves.update(novas)
        with self.assertRaises(p.Recusa):
            self.c.sincronizar(referencia=self.referencia(), confianca=manifesto)
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            self.c.verificar_offline()
        novo = self.f.a.responder(*self.f.pedido(self.did, self.chave))
        self.sincronizar(novo)
        with self.assertRaisesRegex(p.Recusa, "referencia_regressiva_ou_divergente"):
            self.sincronizar(ctx=replace(self.ctx, agora=self.f.t))

    def test_identidade_local_nao_pode_mudar(self):
        self.sincronizar()
        outra = self.cliente(posse_sha256="b"*64)
        with self.assertRaisesRegex(p.Recusa, "identidade_divergente"):
            outra.verificar_offline()

    def test_restaurar_espelho_nao_reabre_revogacao(self):
        self.sincronizar()
        caminho = self.f.area/"cliente-espelho"/"autoridade-lab.sqlite3"
        copia = self.f.area/"cliente-backup.sqlite3"
        with closing(sqlite3.connect(caminho)) as a, closing(sqlite3.connect(copia)) as b:
            a.backup(b)
        self.f.a.revogar(self.f.licenca)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.c.sincronizar(referencia=self.referencia())
        caminho.write_bytes(copia.read_bytes())
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.cliente().verificar_offline()
        self.registro.reconciliar()
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.cliente().verificar_offline()

    def test_falha_commit_nao_libera_acesso(self):
        original = self.registro._confirmar_referencia
        def falha(db):
            original(db)
            raise RuntimeError("interrupcao simulada")
        self.registro._confirmar_referencia = falha
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao simulada"):
                self.sincronizar()
        finally:
            self.registro._confirmar_referencia = original
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.c.verificar_offline()
        self.registro.reconciliar()
        self.c.verificar_offline()

    def test_falta_registro_nao_reprovisiona(self):
        self.sincronizar()
        caminho = self.f.area/"cliente-espelho"/"autoridade-lab.sqlite3"
        caminho.unlink()
        with self.assertRaisesRegex(RecusaRegistro, "registro_indisponivel"):
            self.cliente().verificar_offline()
        self.assertFalse(caminho.exists())

    def test_pacote_invalido_nao_cai_para_legado(self):
        self.sincronizar()
        with self.assertRaises(p.Recusa):
            self.c.sincronizar(referencia=self.referencia(), confianca=b"legado",
                               estado=self.pacote.estado)
        with self.assertRaisesRegex(p.Recusa, "cache_indisponivel"):
            self.c.verificar_offline()


if __name__ == "__main__":
    unittest.main()
