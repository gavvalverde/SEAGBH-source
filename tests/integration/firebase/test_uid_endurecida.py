"""Candidata K70.2: autorização UID e schema, exclusivamente no emulador demo."""
import json
import unittest

from test_rtdb import (
    ATUALIZACAO, LICENCA, REVOGACAO, SENHA_FIXTURE,
    _auth, _database, _expirar_token_emulado, _verificar_emuladores,
)
from test_uid_rtdb import ALVO, AUSENTE, VIZINHA, UID_ADMIN, _conta, _exclusao


class PoliticaUidEndurecidaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _verificar_emuladores()
        cls.admin = _conta("admin-endurecida", UID_ADMIN)["idToken"]
        cls.comum = _conta("comum-endurecida")["idToken"]
        status, conta = _auth("signUp", {"returnSecureToken": True})
        if status != 200:
            raise RuntimeError("Falha preparando conta anônima demo")
        cls.anonimo = conta["idToken"]
        status, _ = _auth("update", {
            "localId": UID_ADMIN, "customAttributes": json.dumps({"admin": True}),
        }, preparar_fixture=True)
        if status != 200:
            raise RuntimeError("Falha preparando token vencido demo")
        status, conta = _auth("signInWithPassword", {
            "email": "admin-endurecida@example.invalid",
            "password": SENHA_FIXTURE, "returnSecureToken": True,
        })
        if status != 200:
            raise RuntimeError("Falha no login demo")
        cls.expirado = _expirar_token_emulado(conta["idToken"])

    def setUp(self):
        # Forma observada, sem copiar nenhum dado/ID real.
        self.legado = {"version": "1.0.0", "url": "https://example.invalid/antigo.exe",
                       "data": "01/01/2030", "obrigatoria": False, "changelog": "Fixture"}
        self.dados = {
            "licenses": {ALVO: {"auto_renew": False}, VIZINHA: LICENCA},
            "revoked": {ALVO: True, VIZINHA: REVOGACAO},
            "updates": {"latest": self.legado, "anterior": {"version": "0.9.0"}},
        }
        self.assertEqual(_database("PUT", "", self.dados, preparar_fixture=True)[0], 200)

    def estado(self):
        status, dados = _database("GET", "", preparar_fixture=True)
        self.assertEqual(status, 200)
        return dados

    def negar(self, resposta):
        self.assertIn(resposta[0], (401, 403))
        self.assertEqual(resposta[1], {"error": "Permission denied"})

    def test_manifesto_legado_continua_legivel_sem_hash(self):
        for token in (None, self.anonimo, self.comum, self.admin):
            self.assertEqual(_database("GET", "updates/latest", token=token), (200, self.legado))
            self.assertEqual(_database("GET", "updates/anterior", token=token),
                             (200, {"version": "0.9.0"}))
            self.assertEqual(_database("GET", f"licenses/{ALVO}", token=token),
                             (200, {"auto_renew": False}))
            self.assertEqual(_database("GET", f"licenses/{AUSENTE}", token=token), (200, None))
            for caminho in ("", "licenses", "revoked", "updates", f"revoked/{ALVO}"):
                self.negar(_database("GET", caminho, token=token))

    def test_identidades_nao_autorizadas_e_admin_expirado_nao_escrevem(self):
        for token in (None, self.anonimo, self.comum, self.expirado):
            for metodo, caminho, corpo in (
                ("PUT", f"licenses/{ALVO}/auto_renew", True),
                ("PATCH", "", _exclusao(ALVO)),
                ("PUT", f"revoked/{ALVO}", True),
                ("PUT", "updates/latest", ATUALIZACAO),
            ):
                self.negar(_database(metodo, caminho, corpo, token=token))
        self.assertEqual(self.estado(), self.dados)

    def test_licenca_formato_legado_e_campos_opcionais(self):
        token = self.admin
        caminho = f"licenses/{ALVO}"
        for campo, valor in (
            ("auto_renew", True),
            ("revoked_at", "2030-01-01T12:34:56.123456"),
            ("expiry_override", "2031-12-31"),
            ("alerts_muted_until", "2031-12-31"),
        ):
            self.assertEqual(_database("PUT", f"{caminho}/{campo}", valor, token=token)[0], 200)
        self.assertEqual(_database("DELETE", f"{caminho}/revoked_at", token=token)[0], 200)
        self.assertEqual(_database("PUT", f"licenses/{AUSENTE}", {"auto_renew": False}, token=token)[0], 200)
        self.assertEqual(_database("GET", f"licenses/{AUSENTE}"), (200, {"auto_renew": False}))

    def test_licenca_recusa_escalar_desconhecidos_e_datas_malformadas(self):
        caminho = f"licenses/{ALVO}"
        for sufixo, valor in (
            ("", True), ("/campo_privado", "fixture"), ("/auto_renew", "true"),
            ("/expiry_override", "2031-13-01"), ("/alerts_muted_until", "texto"),
            ("/revoked_at", "2031-01-01"), ("/revoked_at", "2031-01-01T25:00:00"),
        ):
            self.negar(_database("PUT", caminho+sufixo, valor, token=self.admin))
        self.assertEqual(self.estado(), self.dados)

    def test_patch_exclusao_preserva_vizinhos_com_e_sem_auxiliar(self):
        for presente in (True, False):
            with self.subTest(presente=presente):
                self.setUp()
                if not presente:
                    self.assertEqual(_database("DELETE", f"revoked/{ALVO}", token=self.admin)[0], 200)
                self.assertEqual(_database("PATCH", "", _exclusao(ALVO), token=self.admin)[0], 200)
                esperado = self.dados
                del esperado["licenses"][ALVO]
                del esperado["revoked"][ALVO]
                self.assertEqual(self.estado(), esperado)

    def test_revoked_preserva_booleano_e_timestamp_legado(self):
        for valor in (True, REVOGACAO):
            self.assertEqual(_database("PUT", f"revoked/{AUSENTE}", valor, token=self.admin)[0], 200)
        self.negar(_database("PUT", f"revoked/{AUSENTE}", {"privado": True}, token=self.admin))
        self.negar(_database("GET", f"revoked/{AUSENTE}", token=self.admin))
        self.assertEqual(self.estado()["revoked"][AUSENTE], REVOGACAO)

    def test_manifesto_novo_exige_hash_e_campos_validos(self):
        self.negar(_database("PUT", "updates/latest", self.legado, token=self.admin))
        self.negar(_database("PATCH", "updates/latest", {"version": "3.0.0"}, token=self.admin))
        for campo, valor in (("sha256", "invalido"), ("url", "http://example.invalid/a"),
                             ("version", "abc"), ("obrigatoria", "false"),
                             ("campo_privado", "fixture")):
            self.negar(_database("PUT", "updates/latest", dict(ATUALIZACAO, **{campo: valor}),
                                 token=self.admin))
        self.assertEqual(self.estado(), self.dados)
        novo = dict(ATUALIZACAO, version="3.0.0-rc.1", changelog="Fixture", data="01/01/2030")
        self.assertEqual(_database("PUT", "updates/latest", novo, token=self.admin), (200, novo))
        self.assertEqual(_database("GET", "updates/latest"), (200, novo))
        self.negar(_database("DELETE", "updates/latest/sha256", token=self.admin))
        self.assertEqual(_database("GET", "updates/latest"), (200, novo))

    def test_publicacao_restrita_e_lote_invalido_atomico(self):
        self.negar(_database("DELETE", "updates/latest", token=self.admin))
        self.negar(_database("PUT", "updates/anterior", ATUALIZACAO, token=self.admin))
        self.negar(_database("PUT", "", self.dados, token=self.admin))
        self.negar(_database("PATCH", "", {
            **_exclusao(ALVO), "updates/latest": self.legado,
        }, token=self.admin))
        self.assertEqual(self.estado(), self.dados)


if __name__ == "__main__":
    unittest.main(verbosity=2)
