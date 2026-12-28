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


if __name__ == "__main__":
    unittest.main()
