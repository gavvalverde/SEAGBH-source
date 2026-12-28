"""E.2a: referências e relógio autenticados, somente fixtures."""
from dataclasses import replace
import unittest
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.referencia_lab import (
    ChaveReferencia, EmissorReferenciaLab, SessaoReferenciaLab, _ler, _DOM_RESPOSTA,
)
from tests.unit import test_identidade_licenciamento_v2 as fixtures


class ReferenciaTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.IdentidadeTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.adaptador = self.f.adaptador()
        self.ctx = self.f.f.a.referencia(self.f.f.licenca, self.f.did)
        self.chave = Ed25519PrivateKey.generate()
        self.pin = ChaveReferencia(self.ctx.autoridade, str(uuid4()),
            self.chave.public_key().public_bytes_raw(), self.ctx.agora-1, self.ctx.agora+864000)
        self.e = EmissorReferenciaLab(self.f.f.a, self.pin, assinar=self.assinar)
        self.tick = 1_000_000_000
        self.s = self.sessao()

    def assinar(self, kid, mensagem):
        self.assertEqual(kid, self.pin.kid)
        return self.chave.sign(mensagem)

    def sessao(self, pin=None):
        return SessaoReferenciaLab(self.f.f.raiz, pin or self.pin,
            **{k: getattr(self.ctx, k) for k in ("empresa", "licenca", "ativacao",
                                                "dispositivo", "posse_sha256")},
            monotono=lambda: self.tick)

    def prova(self, pedido):
        return self.f.identidade().assinar_pedido_referencia(pedido,
            empresa=self.ctx.empresa, licenca=self.ctx.licenca,
            ativacao=self.ctx.ativacao, esperado=self.ctx.posse_sha256)

    def resposta(self):
        pedido = self.s.iniciar()
        return self.e.responder(pedido, self.prova(pedido))

    def alterar_assinado(self, wire, **mudancas):
        obj, _, _ = _ler(wire)
        corpo = p._canonico(obj | mudancas)
        return b"EQR2."+p._b64(corpo)+b"."+p._b64(self.chave.sign(_DOM_RESPOSTA+corpo))

    def test_referencia_atual_e_tempo_conservador(self):
        wire = self.resposta()
        self.tick += 1_100_000_000
        ref = self.s.receber(wire)
        self.assertEqual(ref.contexto, self.ctx)
        self.assertEqual(self.s.intervalo(), (self.ctx.agora, self.ctx.agora+3))
        self.tick += 5_000_000_000
        self.assertEqual(self.s.intervalo()[1], self.ctx.agora+8)

    def test_replay_na_mesma_e_nova_tentativa(self):
        wire = self.resposta()
        self.s.receber(wire)
        with self.assertRaisesRegex(p.Recusa, "tentativa_ausente"):
            self.s.receber(wire)
        self.s.iniciar()
        with self.assertRaisesRegex(p.Recusa, "pedido_divergente"):
            self.s.receber(wire)
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.s.intervalo()

    def test_reiniciar_exige_ancora_nova(self):
        self.s.receber(self.resposta())
        novo = self.sessao()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            novo.intervalo()

    def test_assinatura_errada_consume_tentativa(self):
        wire = self.resposta()
        prefixo, corpo, sig = wire.split(b".")
        bruto = bytearray(p._decodificar(sig))
        bruto[0] ^= 1
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            self.s.receber(b".".join((prefixo, corpo, p._b64(bytes(bruto)))))
        with self.assertRaisesRegex(p.Recusa, "tentativa_ausente"):
            self.s.receber(wire)

    def test_prova_errada_e_vinculo_errado(self):
        pedido = self.s.iniciar()
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            self.e.responder(pedido, self.chave.sign(pedido.mensagem()))
        outro = replace(pedido, ativacao=str(uuid4()))
        with self.assertRaisesRegex(p.Recusa, "pedido_divergente"):
            self.prova(outro)
        with self.assertRaisesRegex(p.Recusa, "vinculo_divergente"):
            self.e.responder(outro, self.prova(pedido))

    def test_pin_nao_pode_reusar_chave_raiz_ou_papel(self):
        raiz = self.f.f.raiz
        with self.assertRaisesRegex(p.Recusa, "pin_incompativel"):
            self.sessao(replace(self.pin, publica=raiz.publica))
        kid, chave = self.f.f.chaves["estado"]
        pin = replace(self.pin, kid=kid, publica=chave.public_key().public_bytes_raw())
        emissor = EmissorReferenciaLab(self.f.f.a, pin, assinar=lambda _, msg: chave.sign(msg))
        pedido = self.s.iniciar()
        with self.assertRaisesRegex(p.Recusa, "chave_reutilizada"):
            emissor.responder(pedido, self.prova(pedido))

    def test_pin_nao_pode_ser_chave_de_dispositivo(self):
        pin = replace(self.pin, publica=self.f.pub)
        with self.assertRaisesRegex(p.Recusa, "chave_reutilizada"):
            self.sessao(pin)
        emissor = EmissorReferenciaLab(self.f.f.a, pin, assinar=lambda *_: b"")
        pedido = self.s.iniciar()
        with self.assertRaisesRegex(p.Recusa, "chave_reutilizada"):
            emissor.responder(pedido, self.prova(pedido))

    def test_pin_errado_nao_autentica(self):
        wire = self.resposta()
        outra = self.sessao(replace(self.pin, publica=Ed25519PrivateKey.generate()
                                   .public_key().public_bytes_raw()))
        outra.iniciar()
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            outra.receber(wire)

    def test_latencia_e_expiracao(self):
        wire = self.resposta()
        self.tick += 30_000_000_000
        with self.assertRaisesRegex(p.Recusa, "tentativa_expirada"):
            self.s.receber(wire)
        wire = self.resposta()
        self.tick += 28_100_000_000
        with self.assertRaisesRegex(p.Recusa, "referencia_expirada"):
            self.s.receber(wire)

    def test_monotono_regressivo_invalida_ancora(self):
        self.s.receber(self.resposta())
        self.tick -= 1
        with self.assertRaisesRegex(p.Recusa, "monotono_regressivo"):
            self.s.intervalo()
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.s.intervalo()

    def test_tempo_e_pisos_regressivos_mesmo_assinados(self):
        self.s.receber(self.resposta())
        self.f.f.t += 1
        self.s.receber(self.resposta())
        wire = self.resposta()
        with self.assertRaisesRegex(p.Recusa, "tempo_autoritativo_regressivo"):
            self.s.receber(self.alterar_assinado(wire, agora=self.ctx.agora,
                expira_em=self.ctx.agora+30))
        wire = self.resposta()
        with self.assertRaisesRegex(p.Recusa, "referencia_regressiva_ou_divergente"):
            self.s.receber(self.alterar_assinado(wire,
                estado=dict(revisao=self.ctx.estado.revisao, sha256="a"*64)))

    def test_negativa_independente_de_assinador_comercial(self):
        self.s.receber(self.resposta())
        self.f.f.a.revogar(self.ctx.licenca)
        self.f.f.a.assinar = lambda *args: self.fail("assinador comercial chamado")
        ref = self.s.receber(self.resposta())
        self.assertTrue(ref.contexto.bloqueio_terminal)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.s.intervalo()
        wire = self.resposta()
        with self.assertRaisesRegex(p.Recusa, "terminal_regressivo"):
            self.s.receber(self.alterar_assinado(wire, bloqueio_terminal=False))

    def test_regularizacao_sem_estado_publicado_e_prazo(self):
        self.s.receber(self.resposta())
        prazo = self.f.f.a.regularizar(self.ctx.licenca)
        ref = self.s.receber(self.resposta())
        self.assertEqual(ref.regularizar_ate, prazo)
        wire = self.resposta()
        with self.assertRaisesRegex(p.Recusa, "regularizacao_regressiva"):
            self.s.receber(self.alterar_assinado(wire, regularizar_ate=None))
        self.s.receber(self.resposta())
        self.tick += (p.MAX_GRACA-1)*1_000_000_000
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.s.intervalo()

    def test_ancora_expira_sem_relogio_civil(self):
        self.s.receber(self.resposta())
        self.tick += p.MAX_OFFLINE*1_000_000_000
        with self.assertRaisesRegex(p.Recusa, "ancora_expirada"):
            self.s.intervalo()

    def test_falha_commit_emissor_nao_entrega_referencia(self):
        pedido = self.s.iniciar()
        prova = self.prova(pedido)
        reg = self.f.f.registro
        original = reg._confirmar_referencia
        def falha(db):
            raise RuntimeError("interrupcao")
        reg._confirmar_referencia = falha
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao"):
                self.e.responder(pedido, prova)
        finally:
            reg._confirmar_referencia = original
        with self.assertRaisesRegex(p.Recusa, "ancora_ausente"):
            self.s.intervalo()


if __name__ == "__main__":
    unittest.main()
