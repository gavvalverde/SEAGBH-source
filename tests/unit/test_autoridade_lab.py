"""Regressões da autoridade com chaves efêmeras e processos descartáveis."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src.core.historico_licencas import HistoricoLicencas
from tools.autorizacao_v2.adaptador import AdaptadorMigracao, Desafio
from tools.autorizacao_v2.estado import EstadoMigracao
from tools.autorizacao_v2.protocolo import Recusa
from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.autoridade_lab.autoridade import AutoridadeLaboratorio
from tools.reconciliacao.armazenamento import (
    ReconciliacaoLaboratorio, importar_historico_sintetico, preparar_evidencia,
)
from tools.reconciliacao.fixtures import AGORA, bytes_historico, local, remoto, snapshot
from tools.reconciliacao.modelo import ConfirmacaoSimulada, IDADE_MAXIMA


def _chaves(sufixo):
    return {tipo: ("lab-"+tipo+"-"+sufixo, Ed25519PrivateKey.generate())
            for tipo in ("autorizacao", "revogacao")}


def _serializar(chaves):
    # Somente chaves efêmeras de teste, transportadas pelo IPC de spawn, nunca logadas.
    return {tipo: (kid, chave.private_bytes_raw()) for tipo, (kid, chave) in chaves.items()}


def _registro(raiz):
    return RegistroAutoridade(raiz/"autoridade", raiz/"referencia", identidade="lab-autoridade")


def _worker(raiz, chaves, nonce, modo, inicio, resultados):
    registro = _registro(Path(raiz))
    privadas = {tipo: (kid, Ed25519PrivateKey.from_private_bytes(dados))
                for tipo, (kid, dados) in chaves.items()}
    autoridade = AutoridadeLaboratorio(registro, privadas)
    if modo != "normal":
        def interromper(db):
            if modo == "depois":
                db.commit()
            os._exit(19)
        registro._confirmar_referencia = interromper
    if not inicio.wait(15):
        raise SystemExit(5)
    try:
        resp = autoridade.responder(Desafio("lab-a", "lab-instalacao", AGORA, nonce),
                                     instalacao_autenticada="lab-instalacao", agora=AGORA)
        resultados.put(("ok", resp.aprovacao is not None))
    except Recusa as erro:
        resultados.put(("recusa", str(erro)))


class AutoridadeLabTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="seg01b3-", dir=base))
        self.raiz = Path(tmp)
        self.registro = _registro(self.raiz)
        self.chaves = _chaves("a")
        self.autoridade = AutoridadeLaboratorio(self.registro, self.chaves)
        self.autoridade.provisionar(agora=AGORA)
        self.h = HistoricoLicencas(self.raiz/"historico")
        self.rec = ReconciliacaoLaboratorio(self.raiz/"derivada")
        importar_historico_sintetico(self.h, ativos=bytes_historico([local()]), excluidos=b"[]")
        self.s = snapshot(remoto())
        ev = preparar_evidencia(self.h, self.s, revisao_lote=1, agora=AGORA)
        caso, = ev.casos
        self.rec.processar(self.h, self.s,
                           (ConfirmacaoSimulada(caso.id, 1, caso.evidencia_sha256, "aprovar"),),
                           revisao_lote=1, agora=AGORA)
        self.autoridade.aprovar(self.rec, self.h, self.s, lid="lab-a",
                                decisao="lab-decisao-a", agora=AGORA)

    def pedido(self, *, agora=AGORA, estado=None, verificador=None):
        return AdaptadorMigracao(
            verificador or self.autoridade.verificador(),
            EstadoMigracao(self.raiz/(estado or "cliente")), self.rec, self.h,
            instalacao="lab-instalacao",
        ).iniciar("lab-a", agora=agora)

    def responder(self, pedido=None, *, agora=AGORA, autoridade=None, **kwargs):
        if pedido is None:
            pedido = self.pedido(agora=agora)
        return (autoridade or self.autoridade).responder(
            pedido.desafio, instalacao_autenticada="lab-instalacao", agora=agora, **kwargs)

    def recusa(self, codigo, fn, *args, **kwargs):
        with self.assertRaisesRegex(Recusa, "^"+codigo+"$"):
            fn(*args, **kwargs)

    def copia(self, pasta):
        alvo = self.raiz/("backup-"+pasta+".sqlite3")
        with closing(sqlite3.connect(self.raiz/pasta/"autoridade-lab.sqlite3")) as a, closing(sqlite3.connect(alvo)) as b:
            a.backup(b)
        return alvo

    def restaurar(self, pasta, copia):
        (self.raiz/pasta/"autoridade-lab.sqlite3").write_bytes(copia.read_bytes())

    def _processos(self, modos):
        ctx = multiprocessing.get_context("spawn")
        inicio, fila = ctx.Event(), ctx.Queue()
        self.addCleanup(fila.join_thread)
        self.addCleanup(fila.close)
        ps = [ctx.Process(target=_worker, args=(str(self.raiz), _serializar(self.chaves),
                                                 str(i+1)*64, modo, inicio, fila))
              for i, modo in enumerate(modos)]
        iniciados = []
        try:
            for p in ps:
                p.start()
                iniciados.append(p)
            inicio.set()
            for p in iniciados:
                p.join(25)
                self.assertFalse(p.is_alive(), "processo não terminou")
            saidas = [p.exitcode for p in iniciados]
            resultados = [fila.get(timeout=5) for modo in modos if modo == "normal"]
            return saidas, resultados
        finally:
            for p in iniciados:
                if p.is_alive():
                    p.kill()
                p.join()
                p.close()

    def test_integracao_com_adaptador_e_dois_clientes(self):
        p = self.pedido()
        r = self.responder(p)
        self.assertIsNotNone(r.aprovacao)
        valor = p.autorizar(checkpoint=r.checkpoint, aprovacao=r.aprovacao, snapshot=self.s, agora=AGORA)
        self.assertEqual(valor.revisao_lote, 1)
        self.assertEqual(EstadoMigracao(self.raiz/"cliente").piso("lab-a"), (2, None))
        outro = self.pedido(estado="outro", agora=AGORA+1)
        r2 = self.responder(outro, agora=AGORA+1)
        self.assertIsNone(r2.aprovacao)
        self.recusa("autoridade_indisponivel", outro.autorizar, checkpoint=r2.checkpoint,
                    aprovacao=None, snapshot=self.s, agora=AGORA+1)

    def test_concorrencia_entre_processos(self):
        saidas, resultados = self._processos(["normal", "normal"])
        self.assertEqual(saidas, [0, 0])
        self.assertCountEqual(resultados, [("ok", True), ("ok", False)])
        self.assertIsNone(self.responder(agora=AGORA+1).aprovacao)

    def test_mesmo_desafio_entre_replicas(self):
        p = self.pedido()
        replica = AutoridadeLaboratorio(_registro(self.raiz), self.chaves)
        def chamar(a):
            try:
                return self.responder(p, autoridade=a).aprovacao is not None
            except Recusa as e:
                return str(e)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(chamar, [self.autoridade, replica])),
                                  [True, "desafio_reutilizado"])

    def test_interrupcao_antes_do_commit(self):
        saidas, resultados = self._processos(["antes"])
        self.assertEqual((saidas, resultados), ([19], []))
        self.assertIsNotNone(self.responder().aprovacao)

    def test_interrupcao_depois_do_commit(self):
        saidas, resultados = self._processos(["depois"])
        self.assertEqual((saidas, resultados), ([19], []))
        self.recusa("reconciliacao_necessaria", self.autoridade.verificador)
        self.registro.reconciliar()
        self.assertIsNone(self.responder().aprovacao)

    def test_backup_da_autoridade_nao_reabre_decisao(self):
        backup = self.copia("autoridade")
        self.assertIsNotNone(self.responder().aprovacao)
        self.restaurar("autoridade", backup)
        self.recusa("reconciliacao_necessaria", self.autoridade.verificador)
        self.registro.reconciliar()
        nova = AutoridadeLaboratorio(_registro(self.raiz), self.chaves)
        self.assertIsNone(self.responder(agora=AGORA+1, autoridade=nova).aprovacao)

    def test_referencia_regressiva_bloqueia_recuperacao(self):
        backup = self.copia("referencia")
        self.assertIsNotNone(self.responder().aprovacao)
        self.restaurar("referencia", backup)
        self.recusa("reconciliacao_necessaria", self.autoridade.verificador)
        self.recusa("referencia_regressiva_ou_divergente", self.registro.reconciliar)

    def test_revogacao_vence_apos_restaurar_cliente(self):
        p = self.pedido()
        r = self.responder(p)
        p.autorizar(checkpoint=r.checkpoint, aprovacao=r.aprovacao, snapshot=self.s, agora=AGORA)
        origem = self.raiz/"cliente"/"autorizacao-v2-lab.sqlite3"
        backup = self.raiz/"cliente-anterior.sqlite3"
        with closing(sqlite3.connect(origem)) as a, closing(sqlite3.connect(backup)) as b:
            a.backup(b)
        self.autoridade.revogar("lab-a", estado_remoto="revogada", revisao_remota=2, agora=AGORA+1)
        p2 = self.pedido(agora=AGORA+1)
        neg = self.responder(p2, agora=AGORA+1)
        self.recusa("licenca_bloqueada", p2.autorizar, checkpoint=neg.checkpoint,
                    aprovacao=None, snapshot=self.s, agora=AGORA+1)
        origem.write_bytes(backup.read_bytes())
        self.assertEqual(EstadoMigracao(self.raiz/"cliente").piso("lab-a"), (2, None))
        outro = self.pedido(agora=AGORA+2)
        cp = self.responder(outro, agora=AGORA+2)
        self.assertIsNone(cp.aprovacao)
        self.recusa("licenca_bloqueada", outro.autorizar, checkpoint=cp.checkpoint,
                    aprovacao=None, snapshot=self.s, agora=AGORA+2)
        self.assertEqual(EstadoMigracao(self.raiz/"cliente").piso("lab-a"), (2, "revogada"))

    def test_rotacao_recusa_replica_e_chave_anterior(self):
        antigo = self.autoridade.verificador()
        replica = AutoridadeLaboratorio(_registro(self.raiz), self.chaves)
        p = self.pedido()
        r = self.responder(p, somente_checkpoint=True)
        novas = _chaves("b")
        self.autoridade.rotacionar(novas, agora=AGORA+1)
        vigente = self.autoridade.verificador()
        self.recusa("autoridade_indisponivel", vigente.verificar, r.checkpoint,
                    tipo="revogacao", agora=AGORA+1, instalacao="lab-instalacao")
        self.assertEqual(antigo.verificar(r.checkpoint, tipo="revogacao", agora=AGORA+1,
                                         instalacao="lab-instalacao")["estado"], "ativa")
        novo = self.pedido(agora=AGORA+1)
        self.recusa("chaves_desatualizadas", self.responder, novo, agora=AGORA+1, autoridade=replica)
        self.recusa("chave_reutilizada", self.autoridade.rotacionar, self.chaves, agora=AGORA+1)
        self.assertIsNotNone(self.responder(novo, agora=AGORA+1).aprovacao)

    def test_relogio_instalacao_e_nonce(self):
        p = self.pedido()
        self.recusa("desafio_invalido", self.autoridade.responder, p.desafio,
                    instalacao_autenticada="lab-outra", agora=AGORA)
        self.recusa("desafio_invalido", self.responder, p, agora=AGORA+60)
        self.assertIsNotNone(self.responder(agora=AGORA+1).aprovacao)
        self.recusa("relogio_regressivo", self.responder, p)
        q = self.pedido(agora=AGORA+2)
        self.assertIsNone(self.responder(q, agora=AGORA+2).aprovacao)
        self.recusa("desafio_reutilizado", self.responder, q, agora=AGORA+2)

    def test_sem_referencia_nao_emite(self):
        (self.raiz/"referencia"/"autoridade-lab.sqlite3").unlink()
        self.recusa("registro_indisponivel", self.autoridade.verificador)
        self.recusa("registro_indisponivel", self.registro.reconciliar)

    def test_snapshot_obsoleto_nao_autoriza(self):
        resposta = self.responder(agora=AGORA+IDADE_MAXIMA)
        self.assertIsNone(resposta.aprovacao)

    def test_revogacao_antes_da_emissao_e_terminal(self):
        self.autoridade.revogar("lab-a", estado_remoto="excluida", revisao_remota=2, agora=AGORA+1)
        p = self.pedido(agora=AGORA+1)
        r = self.responder(p, agora=AGORA+1)
        self.assertIsNone(r.aprovacao)
        self.recusa("licenca_bloqueada", p.autorizar, checkpoint=r.checkpoint,
                    aprovacao=None, snapshot=self.s, agora=AGORA+1)
        self.recusa("revisao_regressiva", self.autoridade.revogar, "lab-a",
                    estado_remoto="revogada", revisao_remota=1, agora=AGORA+2)


if __name__ == "__main__":
    unittest.main()
