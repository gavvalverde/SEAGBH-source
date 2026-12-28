"""Contraprovas offline do contrato SEG-02B; nenhuma chave operacional."""
import base64
from dataclasses import replace
from hashlib import sha256
import json
import unittest
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tools.licenciamento_v2.protocolo import Contexto, Piso, Raiz, Recusa, verificar_conjunto


def id_novo():
    return str(uuid4())


def digest(wire):
    return sha256(wire).hexdigest()


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=")


class ProtocoloV2(unittest.TestCase):
    def setUp(self):
        self.t = 1_800_000_000
        self.autoridade = id_novo()
        self.ids = {k: id_novo() for k in ("empresa", "licenca", "ativacao", "dispositivo")}
        self.vinculo = {**self.ids, "posse_sha256": digest(Ed25519PrivateKey.generate().public_key().public_bytes_raw())}
        self.chaves = {p: (id_novo(), Ed25519PrivateKey.generate())
                       for p in ("confianca", "licenca", "ativacao", "estado", "autorizacao")}
        self.raiz = Raiz(self.autoridade, self.chaves["confianca"][0],
                         self.chaves["confianca"][1].public_key().public_bytes_raw())
        self.docs = {
            p: {"v": 2, "tipo": p, "autoridade": self.autoridade, "kid": kid, "emitida_em": self.t}
            for p, (kid, _) in self.chaves.items()
        }
        self.docs["confianca"].update(revisao=1, expira_em=self.t+864000, chaves=[
            {"kid": kid, "papel": papel, "publica": chave.public_key().public_bytes_raw().hex(),
             "inicio": self.t-100, "fim": self.t+864000}
            for papel, (kid, chave) in self.chaves.items() if papel != "confianca"])
        self.docs["licenca"].update(empresa=self.ids["empresa"], licenca=self.ids["licenca"],
                                    revisao=1, plano="vitalicio", direitos=["equipalvo:uso"],
                                    limite=3, inicio=self.t, fim=None)
        self.docs["ativacao"].update(**self.vinculo, revisao=1, inicio=self.t, fim=self.t+604800)
        self.docs["estado"].update(**self.vinculo, revisao=1, situacao="ativa",
                                   revogada_em=None, regularizar_ate=None, expira_em=self.t+259200)
        self.docs["autorizacao"].update(**self.vinculo, inicio=self.t, fim=self.t+259200)
        self.pacote = self.montar()
        self.ctx = self.contexto(self.pacote)

    def assinar(self, p, *, corpo=None, dominio=None, chave=None):
        if corpo is None:
            corpo = json.dumps(self.docs[p], sort_keys=True, ensure_ascii=True,
                               separators=(",", ":")).encode("ascii")
        chave = chave or self.chaves[p][1]
        sig = chave.sign(b"Equipalvo/v2/" + (dominio or p).encode("ascii") + b"\0" + corpo)
        return b"EQ2." + b64(corpo) + b"." + b64(sig)

    def montar(self):
        c, l = self.assinar("confianca"), self.assinar("licenca")
        self.docs["ativacao"]["licenca_sha256"] = digest(l)
        a = self.assinar("ativacao")
        self.docs["estado"].update(licenca_sha256=digest(l), ativacao_sha256=digest(a))
        e = self.assinar("estado")
        self.docs["autorizacao"]["estado_sha256"] = digest(e)
        u = self.assinar("autorizacao")
        return dict(confianca=c, licenca=l, ativacao=a, estado=e, autorizacao=u)

    def contexto(self, pacote, agora=None):
        return Contexto(self.autoridade, **self.vinculo, agora=self.t if agora is None else agora,
                        confianca=Piso(self.docs["confianca"]["revisao"], digest(pacote["confianca"])),
                        estado=Piso(self.docs["estado"]["revisao"], digest(pacote["estado"])),
                        bloqueio_terminal=False)

    def verificar(self, pacote=None, ctx=None, raiz=None):
        return verificar_conjunto(raiz=raiz or self.raiz, contexto=ctx or self.ctx,
                                   **(pacote or self.pacote))

    def recusar(self, codigo, pacote=None, ctx=None, raiz=None):
        with self.assertRaisesRegex(Recusa, "^" + codigo + "$"):
            self.verificar(pacote, ctx, raiz)

    def test_vitalicio_nao_e_offline_permanente(self):
        r = self.verificar()
        self.assertEqual(r.valida_ate, self.t+259200)
        self.assertEqual(r.limite_dispositivos, 3)
        self.assertEqual(r.direitos, ("equipalvo:uso",))
        self.assertEqual(self.verificar(ctx=replace(self.ctx, agora=self.t+259199)).situacao, "ativa")
        self.recusar("estado_expirado", ctx=replace(self.ctx, agora=self.t+259200))

    def test_expiracao_comercial_vence_offline(self):
        self.docs["licenca"].update(plano="mensal", fim=self.t+3600)
        self.docs["ativacao"]["fim"] = self.t+3600
        self.docs["autorizacao"]["fim"] = self.t+3600
        p = self.montar()
        self.assertEqual(self.verificar(p, self.contexto(p)).valida_ate, self.t+3600)
        self.recusar("vigencia_invalida", p, self.contexto(p, self.t+3600))

    def test_graca_limite_exato(self):
        self.docs["estado"].update(situacao="regularizacao", revogada_em=self.t,
                                  regularizar_ate=self.t+86400)
        self.docs["autorizacao"]["fim"] = self.t+86400
        p = self.montar()
        self.assertEqual(self.verificar(p, self.contexto(p, self.t+86399)).situacao, "regularizacao")
        self.recusar("regularizacao_expirada", p, self.contexto(p, self.t+86400))
        self.docs["estado"]["regularizar_ate"] += 1
        p = self.montar()
        self.recusar("regularizacao_expirada", p, self.contexto(p))

    def test_negativa_vence_autorizacao(self):
        for situacao in ("revogada", "excluida"):
            with self.subTest(situacao=situacao):
                self.docs["estado"].update(revisao=2, situacao=situacao)
                p = self.montar()
                p["autorizacao"] = self.pacote["autorizacao"]
                self.recusar("estado_negativo", p, self.contexto(p))

    def test_bloqueio_terminal_persistido(self):
        self.recusar("bloqueio_terminal", ctx=replace(self.ctx, bloqueio_terminal=True))

    def test_replay_e_conflito_mesma_revisao(self):
        for revisao in (1, 2):
            with self.subTest(revisao=revisao):
                self.docs["estado"].update(revisao=revisao, expira_em=self.t+100)
                self.docs["autorizacao"]["fim"] = self.t+100
                novo = self.montar()
                self.assertEqual(self.verificar(novo, self.contexto(novo)).valida_ate, self.t+100)
                self.recusar("referencia_divergente", self.pacote, self.contexto(novo))

    def test_escopo_de_empresa_instalacao_e_posse(self):
        for campo in ("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256"):
            with self.subTest(campo=campo):
                valor = "a"*64 if campo == "posse_sha256" else id_novo()
                self.recusar("vinculo_divergente", ctx=replace(self.ctx, **{campo: valor}))

    def test_raiz_errada(self):
        outra = replace(self.raiz, publica=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        self.recusar("assinatura_invalida", raiz=outra)

    def test_dominio_errado(self):
        p = dict(self.pacote, autorizacao=self.assinar("autorizacao", dominio="licenca"))
        self.recusar("assinatura_invalida", p)

    def test_papel_errado(self):
        self.docs["autorizacao"]["kid"] = self.chaves["licenca"][0]
        p = dict(self.pacote, autorizacao=self.assinar("autorizacao", chave=self.chaves["licenca"][1]))
        self.recusar("chave_nao_autorizada", p)

    def test_manifesto_nao_pode_reutilizar_material(self):
        self.docs["confianca"]["chaves"][1]["publica"] = self.docs["confianca"]["chaves"][0]["publica"]
        p = self.montar()
        self.recusar("chave_reutilizada", p, self.contexto(p))

    def test_rotacao_e_replay_de_manifesto(self):
        antigo = self.pacote
        self.docs["confianca"]["revisao"] = 2
        kid, chave = id_novo(), Ed25519PrivateKey.generate()
        entrada = next(k for k in self.docs["confianca"]["chaves"] if k["papel"] == "autorizacao")
        entrada.update(kid=kid, publica=chave.public_key().public_bytes_raw().hex())
        self.chaves["autorizacao"] = kid, chave
        self.docs["autorizacao"]["kid"] = kid
        novo = self.montar()
        ctx = self.contexto(novo)
        self.verificar(novo, ctx)
        self.recusar("referencia_divergente", antigo, ctx)
        self.recusar("chave_nao_autorizada", dict(novo, autorizacao=antigo["autorizacao"]), ctx)

    def test_validade_da_chave_reduz_prazo(self):
        self.docs["confianca"]["chaves"][0]["fim"] = self.t+100
        p = self.montar()
        self.assertEqual(self.verificar(p, self.contexto(p)).valida_ate, self.t+100)
        self.recusar("chave_fora_da_validade", p, self.contexto(p, self.t+100))

    def test_autorizacao_nao_pode_estender_estado(self):
        self.docs["autorizacao"]["fim"] += 1
        p = self.montar()
        self.recusar("cadeia_temporal", p, self.contexto(p))

    def test_troca_de_licenca_assinada(self):
        self.docs["licenca"]["limite"] = 99
        p = dict(self.pacote, licenca=self.assinar("licenca"))
        self.recusar("cadeia_divergente", p)

    def test_troca_de_estado_assinado(self):
        self.docs["estado"]["revisao"] += 1
        novo = self.montar()
        novo["autorizacao"] = self.pacote["autorizacao"]
        self.recusar("cadeia_divergente", novo, self.contexto(novo))

    def test_versao_desconhecida_e_booleano(self):
        for versao in (1, 3, True, "2"):
            with self.subTest(versao=versao):
                self.docs["autorizacao"]["v"] = versao
                self.recusar("esquema_invalido", dict(self.pacote, autorizacao=self.assinar("autorizacao")))

    def test_json_ambiguo(self):
        corpo = b'{"v":2,"v":2}'
        self.recusar("json_duplicado", dict(self.pacote, autorizacao=self.assinar("autorizacao", corpo=corpo)))
        self.recusar("json_nao_canonico", dict(self.pacote, autorizacao=self.assinar("autorizacao", corpo=b'{ }')))
        self.recusar("numero_invalido", dict(self.pacote, autorizacao=self.assinar("autorizacao", corpo=b'{"v":2.0}')))

    def test_wire_invalido(self):
        for wire, codigo in ((b"x"*22001, "envelope_invalido"), (b"EQ1.YQ.YQ", "envelope_invalido"),
                             (b"EQ2.YQ=.YQ", "base64_invalida"), (b"EQ2.YR.YQ", "base64_nao_canonica"),
                             (b"EQ2.YQ.YQ", "tamanho_invalido")):
            with self.subTest(codigo=codigo):
                self.recusar(codigo, dict(self.pacote, autorizacao=wire))

    def test_assinatura_adulterada(self):
        partes = self.pacote["autorizacao"].split(b".")
        sig = bytearray(base64.urlsafe_b64decode(partes[2]+b"=="))
        sig[0] ^= 1
        partes[2] = b64(bytes(sig))
        self.recusar("assinatura_invalida", dict(self.pacote, autorizacao=b".".join(partes)))

    def test_campo_extra(self):
        self.docs["autorizacao"]["alg"] = "none"
        self.recusar("esquema_invalido", dict(self.pacote, autorizacao=self.assinar("autorizacao")))

    def test_confianca_expira_independente(self):
        self.docs["confianca"]["expira_em"] = self.t+10
        p = self.montar()
        self.assertEqual(self.verificar(p, self.contexto(p)).valida_ate, self.t+10)
        self.recusar("confianca_expirada", p, self.contexto(p, self.t+10))


if __name__ == "__main__":
    unittest.main()
