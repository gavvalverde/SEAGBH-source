"""Regressões offline do laboratório SEG-01B.1, com processos descartáveis."""
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.core.historico_licencas import HistoricoLicencas
from tools.reconciliacao import armazenamento
from tools.reconciliacao.armazenamento import (
    ReconciliacaoLaboratorio, importar_historico_sintetico, preparar_evidencia,
)
from tools.reconciliacao.fixtures import AGORA, bytes_historico, local, remoto, snapshot
from tools.reconciliacao.modelo import ConfirmacaoSimulada, ErroReconciliacao, IDADE_MAXIMA


def _abrir(raiz):
    return HistoricoLicencas(raiz / "historico"), ReconciliacaoLaboratorio(raiz / "derivado")


def _aprovar(h, s, *, rev=1, agora=AGORA, lid="lab-a", decisao="aprovar"):
    ev = preparar_evidencia(h, s, revisao_lote=rev, agora=agora)
    caso = next(c for c in ev.casos if c.id == lid)
    return ConfirmacaoSimulada(lid, rev, caso.evidencia_sha256, decisao)


class ReconciliacaoTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="seg01b1-test-", dir=base))
        self.raiz = Path(tmp)
        self.h, self.db = _abrir(self.raiz)
        self.s = snapshot(remoto())

    def importar(self, ativos=None, excluidos=()):
        return importar_historico_sintetico(
            self.h, ativos=bytes_historico([local()] if ativos is None else ativos),
            excluidos=bytes_historico(excluidos),
        )

    def avaliar(self, s=None, decisoes=(), *, rev=1, agora=AGORA):
        return self.db.processar(self.h, self.s if s is None else s, decisoes,
                                 revisao_lote=rev, agora=agora)

    def reabrir(self):
        return _abrir(self.raiz)[1].relatorio_atual()

    def erro(self, codigo, fn, *args, **kwargs):
        with self.assertRaises(ErroReconciliacao) as cm:
            fn(*args, **kwargs)
        self.assertEqual(str(cm.exception), codigo)

    def sql(self, comando, params=(), *, origem="derivado/reconciliacao-lab.sqlite3"):
        with closing(sqlite3.connect(self.raiz / origem)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            return conn.execute(comando, params).fetchall()

    def test_elegivel_so_com_confirmacao_exata_e_reabertura(self):
        self.importar()
        aprovado = _aprovar(self.h, self.s)
        resultado = self.avaliar(decisoes=(aprovado,))
        self.assertEqual(resultado, {"estados": {"elegivel": 1}, "motivos": {"confirmacao_exata": 1}})
        self.assertEqual(self.reabrir(), resultado)
        self.assertEqual(self.avaliar(decisoes=(aprovado,)), resultado)
        self.assertEqual(self.sql("SELECT count(*) FROM lotes"), [(1,)])
        self.assertEqual(self.sql("SELECT count(*) FROM casos"), [(1,)])

    def test_remoto_ativo_sozinho_fica_pendente(self):
        self.importar()
        self.assertEqual(self.avaliar()["estados"], {"pendente": 1})
        self.assertEqual(self.reabrir()["motivos"], {"confirmacao_ausente": 1})

    def test_cruzamento_de_estados_em_um_lote(self):
        self.importar([local("lab-r"), local("lab-c"), local("lab-d"), local("lab-m")],
                      [local("lab-x")])
        s = snapshot(remoto("lab-r", estado="revogada"), remoto("lab-x"),
                     remoto("lab-c", plano="mensal"), remoto("lab-d"), remoto("lab-d"))
        self.assertEqual(self.avaliar(s)["estados"],
                         {"revogado": 1, "excluido": 1, "conflito": 1,
                          "duplicado": 1, "dados_insuficientes": 1})
        self.assertEqual(sum(self.reabrir()["estados"].values()), 5)

    def test_confirmacao_nao_resolve_conflito_nem_falta_de_dados(self):
        self.importar()
        for rev, mudancas in enumerate((
            {"cliente": "lab-outro"}, {"plano": "mensal"}, {"expira": "2028-01-01"},
            {"instalacao": ""},
        ), start=1):
            with self.subTest(rev=rev):
                s = snapshot(remoto(**mudancas), revisao=rev)
                ok = _aprovar(self.h, s, rev=rev)
                esperado = "conflito" if rev <= 3 else "dados_insuficientes"
                self.assertEqual(self.avaliar(s, (ok,), rev=rev)["estados"], {esperado: 1})
                self.assertEqual(self.reabrir()["estados"], {esperado: 1})

    def test_revogacao_autenticada_vence_conflitos_e_aprovacoes(self):
        self.importar()
        s = snapshot(remoto(estado="revogada", plano="mensal"), remoto())
        ok = _aprovar(self.h, s)
        self.assertEqual(self.avaliar(s, (ok, ok))["estados"], {"revogado": 1})
        posterior = snapshot(remoto(), revisao=2)
        novo = _aprovar(self.h, posterior, rev=2)
        self.assertEqual(self.avaliar(posterior, (novo,), rev=2)["estados"], {"revogado": 1})
        self.assertEqual(self.reabrir()["estados"], {"revogado": 1})

    def test_exclusao_local_nao_promove_mesmo_com_aprovacao(self):
        self.importar([], [local()])
        ok = _aprovar(self.h, self.s)
        self.assertEqual(self.avaliar(decisoes=(ok,))["estados"], {"excluido": 1})
        self.h.mover(local(), para_excluidos=False)
        novo = _aprovar(self.h, self.s, rev=2)
        self.assertEqual(self.avaliar(decisoes=(novo,), rev=2)["estados"], {"excluido": 1})

    def test_fonte_nao_autenticada_nao_autoriza_nem_instala_bloqueio(self):
        self.importar()
        for rev, estado in enumerate(("ativa", "revogada"), start=1):
            s = snapshot(remoto(estado=estado), revisao=90+rev, autenticado=False)
            ok = _aprovar(self.h, s, rev=rev)
            self.assertEqual(self.avaliar(s, (ok,), rev=rev)["estados"], {"dados_insuficientes": 1})
        self.assertEqual(self.sql("SELECT count(*) FROM bloqueios"), [(0,)])
        ok = _aprovar(self.h, self.s, rev=3)
        self.assertEqual(self.avaliar(decisoes=(ok,), rev=3)["estados"], {"elegivel": 1})

    def test_frescor_exato_e_tempo_futuro(self):
        self.importar()
        for rev, delta in enumerate((IDADE_MAXIMA - 1, IDADE_MAXIMA, -1), start=1):
            s = snapshot(remoto(), revisao=rev, observado_em=AGORA-delta)
            ok = _aprovar(self.h, s, rev=rev)
            esperado = "elegivel" if rev == 1 else "dados_insuficientes"
            self.assertEqual(self.avaliar(s, (ok,), rev=rev)["estados"], {esperado: 1})

    def test_snapshot_retrocedido_ou_reusado_com_outro_conteudo(self):
        self.importar()
        s = snapshot(remoto(), revisao=3)
        original = self.avaliar(s)
        self.erro("snapshot_retrocedeu", self.avaliar, self.s, rev=2)
        divergente = snapshot(remoto(estado="revogada"), revisao=3)
        self.erro("snapshot_em_conflito", self.avaliar, divergente, rev=2)
        self.assertEqual(self.reabrir(), original)
        self.assertEqual(self.sql("SELECT count(*) FROM lotes"), [(1,)])

    def test_mudanca_e_reversao_de_fatos_invalidam_aprovacao_velha(self):
        self.importar()
        ok = _aprovar(self.h, self.s)
        self.avaliar(decisoes=(ok,))
        self.h.atualizar(local(), emissao="2026-02-01")
        self.erro("revisao_em_conflito", self.avaliar, decisoes=(ok,))
        self.assertEqual(self.avaliar(decisoes=(ok,), rev=2)["motivos"],
                         {"confirmacao_desatualizada": 1})
        self.h.atualizar(local(emissao="2026-02-01"), emissao=local()["emissao"])
        self.assertEqual(self.avaliar(decisoes=(ok,), rev=3)["motivos"],
                         {"confirmacao_desatualizada": 1})
        self.erro("lote_retrocedeu", self.avaliar, decisoes=(ok,))

    def test_confirmacao_de_outro_registro_ou_digest_nao_promove(self):
        self.importar([local(), local("lab-b")])
        s = snapshot(remoto(), remoto("lab-b"))
        ok = _aprovar(self.h, s)
        trocada = replace(ok, id="lab-b")
        self.assertEqual(self.avaliar(s, (trocada,))["estados"], {"pendente": 2})
        self.assertEqual(self.reabrir()["motivos"],
                         {"confirmacao_ausente": 1, "confirmacao_desatualizada": 1})

    def test_confirmacoes_contraditorias_sao_duplicadas(self):
        self.importar()
        ok = _aprovar(self.h, self.s)
        self.assertEqual(self.avaliar(decisoes=(ok, replace(ok, decisao="reter")))["estados"],
                         {"duplicado": 1})

    def test_reter_e_revisao_imutavel(self):
        self.importar()
        nao = _aprovar(self.h, self.s, decisao="reter")
        self.assertEqual(self.avaliar(decisoes=(nao,))["motivos"], {"retido": 1})
        self.erro("revisao_em_conflito", self.avaliar, decisoes=(replace(nao, decisao="aprovar"),))
        self.assertEqual(self.reabrir()["motivos"], {"retido": 1})

    def test_historico_duplicado_recusado_sem_importacao_parcial(self):
        self.erro("duplicado", self.importar, [local()], [local()])
        self.assertFalse((self.raiz / "historico").exists())
        self.assertFalse((self.raiz / "derivado").exists())

    def test_origens_integrais_e_relatorio_sanitizado(self):
        a, b = bytes_historico([local()]), bytes_historico([local("lab-sentinela")])
        importar_historico_sintetico(self.h, ativos=a, excluidos=b)
        resultado = self.avaliar(snapshot(remoto(), remoto("lab-sentinela")))
        publicado = json.dumps(resultado)
        for texto in ("lab-sentinela", "lab-titular", "lab-fixture-sem-valor", "lab-a"):
            self.assertNotIn(texto, publicado)
        self.assertEqual(self.sql("SELECT ativos, excluidos FROM originais",
                                  origem="historico/originais.sqlite3"), [(a, b)])
        self.assertEqual(self.h.ler_ativos(), [local()])
        self.assertEqual(self.h.ler_excluidos(), [local("lab-sentinela")])

    def test_entrada_fora_do_laboratorio_e_erro_sem_valor(self):
        self.erro("historico_fora_do_laboratorio", self.importar, [local(cliente="fora-do-lab")])
        self.assertFalse((self.raiz / "historico").exists())
        self.importar()
        self.erro("registro_remoto_invalido", self.avaliar, snapshot(remoto(lid="fora-do-lab")))

    def test_expiracao_exata(self):
        hoje = "2026-12-16"
        self.importar([local(expira=hoje)])
        s = snapshot(remoto(expira=hoje))
        ok = _aprovar(self.h, s)
        self.assertEqual(self.avaliar(s, (ok,))["motivos"], {"prazo_vencido": 1})

    def interromper(self, etapa):
        codigo = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from tests.unit.test_reconciliacao_laboratorio import _abrir, _aprovar, AGORA, remoto, snapshot
from tools.reconciliacao import armazenamento
h, db = _abrir(Path(sys.argv[1]))
s = snapshot(remoto())
ok = _aprovar(h, s, rev=2)
if sys.argv[2] == "antes":
    persistir = armazenamento._persistir
    def interromper(*args):
        persistir(*args)
        os._exit(71)
    with patch.object(armazenamento, "_persistir", interromper):
        db.processar(h, s, (ok,), revisao_lote=2, agora=AGORA)
else:
    db.processar(h, s, (ok,), revisao_lote=2, agora=AGORA)
    os._exit(72)
"""
        saida = subprocess.run([sys.executable, "-B", "-S", "-c", codigo, str(self.raiz), etapa],
                               timeout=40, capture_output=True)
        self.assertEqual(saida.returncode, 71 if etapa == "antes" else 72)
        self.assertFalse(saida.stdout or saida.stderr)

    def test_morte_antes_do_commit_preserva_lote_anterior_e_retoma(self):
        self.importar()
        original = self.avaliar()
        self.interromper("antes")
        self.assertEqual(self.reabrir(), original)
        ok = _aprovar(self.h, self.s, rev=2)
        self.assertEqual(self.avaliar(decisoes=(ok,), rev=2)["estados"], {"elegivel": 1})
        self.assertEqual(self.sql("SELECT revisao FROM lotes ORDER BY revisao"), [(1,), (2,)])

    def test_morte_apos_commit_permite_retry_sem_duplicar(self):
        self.importar()
        self.avaliar()
        self.interromper("depois")
        self.assertEqual(self.reabrir()["estados"], {"elegivel": 1})
        ok = _aprovar(self.h, self.s, rev=2)
        self.assertEqual(self.avaliar(decisoes=(ok,), rev=2), self.reabrir())
        self.assertEqual(self.sql("SELECT count(*) FROM casos WHERE revisao=2"), [(1,)])

    def test_falha_entre_lote_e_resultados_rollback_e_reabertura(self):
        self.importar()
        anterior = self.avaliar()
        with patch.object(armazenamento, "classificar", side_effect=ErroReconciliacao("teste")):
            self.erro("teste", self.avaliar, rev=2)
        self.assertEqual(self.reabrir(), anterior)
        self.assertEqual(self.sql("SELECT count(*) FROM lotes"), [(1,)])

    def test_reabrir_copia_sqlite_e_manter_piso_de_revogacao(self):
        self.importar()
        s = snapshot(remoto(estado="revogada"))
        anterior = self.avaliar(s)
        destino = self.raiz / "backup-sintetico"
        self.db.exportar_copia_sintetica(destino)
        replica = ReconciliacaoLaboratorio(destino)
        self.assertEqual(replica.relatorio_atual(), anterior)
        novo = snapshot(remoto(), revisao=2)
        ok = _aprovar(self.h, novo, rev=2)
        self.assertEqual(replica.processar(self.h, novo, (ok,), revisao_lote=2, agora=AGORA),
                         anterior)
        self.assertEqual(self.reabrir(), anterior)
        self.erro("destino_da_copia_em_uso", self.db.exportar_copia_sintetica, destino)

    def test_indices_unicidade_e_chave_estrangeira_apos_reabertura(self):
        self.importar()
        self.avaliar()
        self.assertEqual(self.sql("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])
        self.assertIn("lotes_remotos", {linha[1] for linha in self.sql("PRAGMA index_list(lotes)")})
        for comando in (
            "INSERT INTO casos SELECT * FROM casos",
            "INSERT INTO casos SELECT 999, id, evidencia, estado, motivo FROM casos",
            "INSERT INTO lotes SELECT * FROM lotes",
        ):
            with self.subTest(comando=comando), self.assertRaises(sqlite3.IntegrityError):
                self.sql(comando)
        self.assertEqual(self.reabrir()["estados"], {"pendente": 1})

    def test_snapshot_conjunto_contem_escritor_concorrente(self):
        self.importar(excluidos=[local("lab-b")])
        codigo = """
import sqlite3, sys
with sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None) as conn:
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as e:
        raise SystemExit(41 if e.sqlite_errorcode == sqlite3.SQLITE_BUSY else 42)
"""
        origem = self.raiz / "historico/historico.sqlite3"
        cmd = [sys.executable, "-B", "-S", "-c", codigo, str(origem)]
        with self.h.snapshot_para_reconciliacao() as grupos:
            self.assertEqual(grupos, ([local()], [local("lab-b")]))
            self.assertEqual(subprocess.run(cmd, timeout=20).returncode, 41)
        self.assertEqual(subprocess.run(cmd, timeout=20).returncode, 0)

    def test_cli_emite_apenas_agregados(self):
        execucao = subprocess.run([sys.executable, "-B", "-S", "-m", "tools.reconciliacao"],
                                   timeout=30, capture_output=True)
        self.assertEqual(execucao.returncode, 0)
        self.assertEqual(execucao.stderr, b"")
        self.assertEqual(json.loads(execucao.stdout), {
            "estados": {"elegivel": 1, "excluido": 1, "revogado": 1},
            "motivos": {"confirmacao_exata": 1, "exclusao_conhecida": 1, "revogacao_conhecida": 1},
        })


if __name__ == "__main__":
    unittest.main()
