"""SEG-02C.1: fixtures sintéticas, sem provedor real."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.autorizacao_v2.protocolo import Recusa as RecusaRegistro
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.autoridade_lab import AutoridadeLicenciamentoLab


class AutoridadeTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(
            prefix="seg02c-", dir=os.environ.get("LOCALAPPDATA") if os.name == "nt" else None))
        self.area = Path(tmp)
        self.t = 1_800_000_000
        self.empresa, self.licenca, aid = (str(uuid4()) for _ in range(3))
        self.chaves = {papel: (str(uuid4()), Ed25519PrivateKey.generate()) for papel in p.TIPOS}
        kid, raiz = self.chaves["confianca"]
        self.raiz = p.Raiz(aid, kid, raiz.public_key().public_bytes_raw())
        self.registro = RegistroAutoridade(self.area/"espelho", self.area/"referencia",
                                         identidade="lab-seg02c-"+aid)
        self.a = self.replica()
        doc = {"v": 2, "tipo": "confianca", "autoridade": aid, "kid": kid,
               "emitida_em": self.t, "expira_em": self.t+864000, "revisao": 1,
               "chaves": [{"kid": k, "papel": papel, "publica": c.public_key().public_bytes_raw().hex(),
                           "inicio": self.t-10, "fim": self.t+864000}
                          for papel, (k, c) in self.chaves.items() if papel != "confianca"]}
        corpo = p._canonico(doc)
        manifesto = b"EQ2."+p._b64(corpo)+b"."+p._b64(raiz.sign(b"Equipalvo/v2/confianca\0"+corpo))
        self.a.provisionar(manifesto)
        self.a.cadastrar_licenca(empresa=self.empresa, licenca=self.licenca, plano="vitalicio",
                                 limite=1, inicio=self.t, fim=None)

    def replica(self, assinador=None):
        return AutoridadeLicenciamentoLab(self.registro, self.raiz,
                                         assinar=assinador or self.assinar, relogio=lambda: self.t)

    def assinar(self, papel, kid, mensagem):
        self.assertNotEqual(papel, "confianca")
        self.assertEqual(kid, self.chaves[papel][0])
        return self.chaves[papel][1].sign(mensagem)

    def dispositivo(self):
        did, chave = str(uuid4()), Ed25519PrivateKey.generate()
        self.a.cadastrar_dispositivo(self.licenca, did, chave.public_key().public_bytes_raw())
        return did, chave

    def pedido(self, did, chave):
        d = self.a.iniciar(self.licenca, did)
        return d.nonce, chave.sign(d.mensagem)

    def verificar(self, pacote, did):
        return p.verificar_conjunto(raiz=self.raiz, contexto=self.a.referencia(self.licenca, did),
                                    **asdict(pacote))

    def test_emissao_e_renovacao_mesma_vaga(self):
        did, chave = self.dispositivo()
        anterior = self.a.responder(*self.pedido(did, chave))
        a = self.verificar(anterior, did)
        self.assertEqual(a.valida_ate, self.t+259200)
        self.t += 1
        novo = self.a.responder(*self.pedido(did, chave))
        b = self.verificar(novo, did)
        self.assertEqual(a.ativacao, b.ativacao)
        self.assertEqual(b.revisao_estado, 2)
        with self.assertRaisesRegex(p.Recusa, "referencia_divergente"):
            self.verificar(anterior, did)

    def test_prova_errada_e_replay(self):
        did, chave = self.dispositivo()
        d = self.a.iniciar(self.licenca, did)
        with self.assertRaisesRegex(p.Recusa, "prova_invalida"):
            self.a.responder(d.nonce, Ed25519PrivateKey.generate().sign(d.mensagem))
        sig = chave.sign(d.mensagem)
        self.a.responder(d.nonce, sig)
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.replica().responder(d.nonce, sig)

    def test_desafio_expirado(self):
        did, chave = self.dispositivo()
        pedido = self.pedido(did, chave)
        self.t += 60
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.a.responder(*pedido)

    def test_dispositivo_nao_cadastrado(self):
        with self.assertRaisesRegex(p.Recusa, "dispositivo_desconhecido"):
            self.a.iniciar(self.licenca, str(uuid4()))

    def test_prova_de_outro_desafio(self):
        did, chave = self.dispositivo()
        n1, sig1 = self.pedido(did, chave)
        n2, sig2 = self.pedido(did, chave)
        with self.assertRaisesRegex(p.Recusa, "prova_invalida"):
            self.a.responder(n2, sig1)
        self.a.responder(n2, sig2)

    def test_disputa_ultima_vaga(self):
        pares = [self.dispositivo(), self.dispositivo()]
        pedidos = [self.pedido(*x) for x in pares]
        def responder(pedido):
            try:
                return self.replica().responder(*pedido)
            except p.Recusa as e:
                return str(e)
        with ThreadPoolExecutor(max_workers=2) as pool:
            resultados = list(pool.map(responder, pedidos))
        self.assertEqual(sum(x == "limite_dispositivos" for x in resultados), 1)
        vencedor = next(i for i, x in enumerate(resultados) if x != "limite_dispositivos")
        self.verificar(resultados[vencedor], pares[vencedor][0])

    def test_revogacao_terminal_independe_de_custodia(self):
        did, chave = self.dispositivo()
        pacote = self.a.responder(*self.pedido(did, chave))
        pendente = self.pedido(did, chave)
        self.replica(lambda *args: self.fail("não deve assinar")).revogar(self.licenca)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.verificar(pacote, did)
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.a.responder(*pendente)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.a.iniciar(self.licenca, did)

    def test_assinador_incorreto_nao_reserva_vaga(self):
        did, chave = self.dispositivo()
        pedido = self.pedido(did, chave)
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            self.replica(lambda papel, kid, msg: Ed25519PrivateKey.generate().sign(msg)).responder(*pedido)
        with self.assertRaisesRegex(p.Recusa, "ativacao_ausente"):
            self.a.referencia(self.licenca, did)
        self.verificar(self.a.responder(*pedido), did)

    def test_relogio_regressivo(self):
        did, chave = self.dispositivo()
        self.t += 1
        self.a.iniciar(self.licenca, did)
        self.t -= 1
        with self.assertRaisesRegex(p.Recusa, "relogio_regressivo"):
            self.a.iniciar(self.licenca, did)

    def test_restauracao_espelho_nao_reabre_nonce(self):
        did, chave = self.dispositivo()
        pedido = self.pedido(did, chave)
        caminho = self.area/"espelho"/"autoridade-lab.sqlite3"
        copia = self.area/"backup.sqlite3"
        with closing(sqlite3.connect(caminho)) as a, closing(sqlite3.connect(copia)) as b:
            a.backup(b)
        pacote = self.a.responder(*pedido)
        caminho.write_bytes(copia.read_bytes())
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.a.responder(*pedido)
        self.registro.reconciliar()
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.a.responder(*pedido)
        self.verificar(pacote, did)

    def test_perda_resposta_apos_commit_referencia(self):
        did, chave = self.dispositivo()
        pedido = self.pedido(did, chave)
        original = self.registro._confirmar_referencia
        def falhar(db):
            original(db)
            raise RuntimeError("interrupcao simulada")
        self.registro._confirmar_referencia = falhar
        try:
            with self.assertRaisesRegex(RuntimeError, "interrupcao simulada"):
                self.a.responder(*pedido)
        finally:
            self.registro._confirmar_referencia = original
        with self.assertRaisesRegex(RecusaRegistro, "reconciliacao_necessaria"):
            self.a.responder(*pedido)
        self.registro.reconciliar()
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.a.responder(*pedido)
        # Novo desafio reusa a vaga, sem reapresentar a resposta perdida.
        self.verificar(self.a.responder(*self.pedido(did, chave)), did)


    def manifesto(self, chaves, revisao):
        kid, raiz = self.chaves["confianca"]
        doc = {"v": 2, "tipo": "confianca", "autoridade": self.raiz.autoridade, "kid": kid,
               "emitida_em": self.t, "expira_em": self.t+864000, "revisao": revisao,
               "chaves": [{"kid": k, "papel": papel, "publica": c.public_key().public_bytes_raw().hex(),
                           "inicio": self.t, "fim": self.t+864000}
                          for papel, (k, c) in chaves.items() if papel != "confianca"]}
        corpo = p._canonico(doc)
        return b"EQ2."+p._b64(corpo)+b"."+p._b64(raiz.sign(b"Equipalvo/v2/confianca\0"+corpo))

    def novas_chaves(self):
        return {papel: (str(uuid4()), Ed25519PrivateKey.generate())
                for papel in p.TIPOS if papel != "confianca"}

    def negativa(self, pacote, did, estado, manifesto=None):
        return p.verificar_negativa(raiz=self.raiz, contexto=self.a.referencia(self.licenca, did),
                                    confianca=manifesto or pacote.confianca, estado=estado)

    def test_regularizacao_nao_estende_prazo_nem_reserva(self):
        did, chave = self.dispositivo()
        outro, _ = self.dispositivo()
        pacote = self.a.responder(*self.pedido(did, chave))
        self.t += 100
        r = self.t
        prazo = self.a.regularizar(self.licenca)
        self.assertEqual(prazo, r+86400)
        self.t += 5
        self.assertEqual(self.a.regularizar(self.licenca), prazo)
        with self.assertRaisesRegex(p.Recusa, "estado_desatualizado"):
            self.verificar(pacote, did)
        with self.assertRaisesRegex(p.Recusa, "regularizacao_sem_nova_vaga"):
            self.a.iniciar(self.licenca, outro)
        estado = self.a.publicar_estado(self.licenca, did)
        n = self.negativa(pacote, did, estado)
        self.assertEqual((n.situacao, n.revogada_em, n.regularizar_ate),
                         ("regularizacao", r, prazo))
        novo = self.a.responder(*self.pedido(did, chave))
        self.assertEqual(self.verificar(novo, did).valida_ate, prazo)
        self.t = prazo
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.a.iniciar(self.licenca, did)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.verificar(novo, did)
        terminal = self.a.publicar_estado(self.licenca, did)
        self.assertEqual(self.negativa(pacote, did, terminal).situacao, "revogada")

    def test_publicacao_negativa_falha_e_recupera_sem_conceder(self):
        did, chave = self.dispositivo()
        pacote = self.a.responder(*self.pedido(did, chave))
        self.t += 1
        falha = self.replica(lambda *args: b"")
        falha.revogar(self.licenca)
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            falha.publicar_estado(self.licenca, did)
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.verificar(pacote, did)
        est = self.a.publicar_estado(self.licenca, did)
        n = self.negativa(pacote, did, est)
        self.assertEqual(n.situacao, "revogada")
        self.assertEqual(n.revogada_em, self.t)
        self.assertEqual(n.revisao, 2)
        with self.assertRaisesRegex(p.Recusa, "referencia_divergente"):
            self.negativa(pacote, did, pacote.estado)

    def test_negativa_publicada_para_todas_ativacoes(self):
        outra_licenca = str(uuid4())
        self.a.cadastrar_licenca(empresa=self.empresa, licenca=outra_licenca, plano="vitalicio",
                                 limite=2, inicio=self.t, fim=None)
        self.licenca = outra_licenca
        pares = [self.dispositivo(), self.dispositivo()]
        pacotes = [self.a.responder(*self.pedido(*x)) for x in pares]
        self.a.revogar(self.licenca)
        for (did, _), pacote in zip(pares, pacotes):
            estado = self.a.publicar_estado(self.licenca, did)
            self.assertEqual(self.negativa(pacote, did, estado).situacao, "revogada")

    def test_rotacao_corta_desafios_e_emissao_antiga(self):
        did, chave = self.dispositivo()
        pacote = self.a.responder(*self.pedido(did, chave))
        pendente = self.pedido(did, chave)
        antigas = self.chaves.copy()
        novas = self.novas_chaves()
        self.t += 1
        manifesto = self.manifesto(novas, 2)
        self.a.rotacionar(manifesto)
        with self.assertRaisesRegex(p.Recusa, "desafio_invalido"):
            self.a.responder(*pendente)
        with self.assertRaisesRegex(p.Recusa, "referencia_divergente"):
            self.verificar(pacote, did)
        pedido = self.pedido(did, chave)
        # Réplica de custódia obsoleta devolve assinatura do material antigo.
        obsoleta = self.replica(lambda papel, kid, msg: antigas[papel][1].sign(msg))
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            obsoleta.responder(*pedido)
        self.chaves.update(novas)
        novo = self.a.responder(*pedido)
        self.assertEqual(self.verificar(novo, did).revisao_estado, 2)
        self.assertEqual(novo.confianca, manifesto)

    def test_rotacao_recusa_reuso_e_revisao(self):
        antigas = {k: v for k, v in self.chaves.items() if k != "confianca"}
        novas = self.novas_chaves()
        with self.assertRaisesRegex(p.Recusa, "revisao_divergente"):
            self.a.rotacionar(self.manifesto(novas, 3))
        with self.assertRaisesRegex(p.Recusa, "chave_reutilizada"):
            self.a.rotacionar(self.manifesto(antigas, 2))
        self.a.rotacionar(self.manifesto(novas, 2))
        with self.assertRaisesRegex(p.Recusa, "chave_reutilizada"):
            self.a.rotacionar(self.manifesto(antigas, 3))
        alternativas = self.novas_chaves()
        alternativas["estado"] = (str(uuid4()), antigas["estado"][1])
        with self.assertRaisesRegex(p.Recusa, "chave_reutilizada"):
            self.a.rotacionar(self.manifesto(alternativas, 3))

    def test_recuperar_manifesto_expirado_preserva_negativa(self):
        did, chave = self.dispositivo()
        pacote = self.a.responder(*self.pedido(did, chave))
        self.a.revogar(self.licenca)
        self.t += 864000
        with self.assertRaisesRegex(p.Recusa, "confianca_expirada"):
            self.a.publicar_estado(self.licenca, did)
        novas = self.novas_chaves()
        manifesto = self.manifesto(novas, 2)
        self.a.rotacionar(manifesto)
        self.chaves.update(novas)
        estado = self.a.publicar_estado(self.licenca, did)
        self.assertEqual(self.negativa(pacote, did, estado, manifesto).situacao, "revogada")
        with self.assertRaisesRegex(p.Recusa, "bloqueio_terminal"):
            self.a.iniciar(self.licenca, did)

    def test_negativa_adulterada_e_sem_referencia(self):
        did, chave = self.dispositivo()
        pacote = self.a.responder(*self.pedido(did, chave))
        self.a.revogar(self.licenca)
        estado = self.a.publicar_estado(self.licenca, did)
        partes = estado.split(b".")
        sig = bytearray(p._decodificar(partes[2]))
        sig[0] ^= 1
        partes[2] = p._b64(bytes(sig))
        with self.assertRaisesRegex(p.Recusa, "assinatura_invalida"):
            self.negativa(pacote, did, b".".join(partes))
        self.t += p.MAX_OFFLINE
        with self.assertRaisesRegex(p.Recusa, "negativa_invalida"):
            self.negativa(pacote, did, estado)
        novo = self.a.publicar_estado(self.licenca, did)
        self.assertEqual(self.negativa(pacote, did, novo).situacao, "revogada")


if __name__ == "__main__":
    unittest.main()
