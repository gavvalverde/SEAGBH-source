"""Homologação de chaves efêmeras, autoridade simulada e persistência privada."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src.core.historico_licencas import HistoricoLicencas
from tools.autorizacao_v2.adaptador import AdaptadorMigracao
from tools.autorizacao_v2.estado import EstadoMigracao
from tools.autorizacao_v2.protocolo import DOMINIOS, FINALIDADES, Envelope, Recusa, Verificador, canonico
from tools.reconciliacao.armazenamento import (
    ReconciliacaoLaboratorio, importar_historico_sintetico, preparar_evidencia,
)
from tools.reconciliacao.fixtures import AGORA, bytes_historico, local, remoto, snapshot
from tools.reconciliacao.modelo import ConfirmacaoSimulada, IDADE_MAXIMA

_AUTORIDADE = "lab-autoridade"


def _tempo(dia):
    return int(datetime.fromisoformat(dia).replace(tzinfo=UTC).timestamp())


class AutoridadeFixture:
    """Chaves efêmeras. Cada finalidade tem sua própria chave."""
    def __init__(self):
        self.privadas = {tipo: Ed25519PrivateKey.generate() for tipo in DOMINIOS}

    def publicas(self):
        return {(tipo, _AUTORIDADE, "lab-"+tipo): chave.public_key().public_bytes_raw()
                for tipo, chave in self.privadas.items()}

    def envelope(self, tipo, desafio, fatos, **mudancas):
        doc = {
            "protocolo": 2, "tipo": tipo, "finalidade": FINALIDADES[tipo],
            "autoridade": _AUTORIDADE, "kid": "lab-"+tipo,
            "emitida_em": desafio.iniciado_em, "valida_ate": desafio.iniciado_em+30,
            "fatos": deepcopy(fatos),
        }
        if tipo != "licenca":
            doc["desafio"] = desafio.nonce
        if tipo == "revogacao":
            doc.update(estado="ativa", piso_protocolo=1)
        else:
            doc["decisao"] = "lab-decisao-1"
        doc.update(mudancas)
        return self.assinar(doc, tipo)

    def assinar(self, doc, tipo, *, dominio=None):
        dados = doc if isinstance(doc, bytes) else canonico(doc)
        firma = self.privadas[tipo].sign(DOMINIOS[dominio or tipo]+dados)
        return Envelope(dados, firma)


class AutorizacaoV2Test(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="seg01b2-test-", dir=base))
        self.raiz = Path(tmp)
        self.h = HistoricoLicencas(self.raiz / "historico")
        self.rec = ReconciliacaoLaboratorio(self.raiz / "derivada")
        self.pasta = self.raiz / "estado"
        self.estado = EstadoMigracao(self.pasta)
        self.autoridade = AutoridadeFixture()
        self.verificador = Verificador(self.autoridade.publicas())
        self.s = snapshot(remoto())
        importar_historico_sintetico(self.h, ativos=bytes_historico([local()]), excluidos=b"[]")
        self.fatos = self._reconciliar(self.s)

    def _reconciliar(self, snap, *, rev=1, agora=AGORA, aprovar=True):
        ev = preparar_evidencia(self.h, snap, revisao_lote=rev, agora=agora)
        caso, = ev.casos
        votos = (ConfirmacaoSimulada(caso.id, rev, caso.evidencia_sha256, "aprovar"),) if aprovar else ()
        self.rec.processar(self.h, snap, votos, revisao_lote=rev, agora=agora)
        return {
            "licenca": "lab-a", "instalacao": snap.registros[0].instalacao, "plano": "anual",
            "direitos": ["equipalvo:uso"], "inicio": _tempo(local()["emissao"]),
            "fim": _tempo(local()["expira"]), "revisao_lote": rev,
            "revisao_remota": snap.revisao, "evidencia_sha256": caso.evidencia_sha256,
        }

    def tentativa(self, *, agora=AGORA, instalacao="lab-instalacao", estado=None):
        return AdaptadorMigracao(
            self.verificador, estado or EstadoMigracao(self.pasta), self.rec, self.h,
            instalacao=instalacao,
        ).iniciar("lab-a", agora=agora)

    def avaliar(self, pedido=None, *, checkpoint=True, aprovacao=True, agora=AGORA, snap=None):
        pedido = pedido or self.tentativa(agora=agora)
        if checkpoint is True:
            checkpoint = self.cp(pedido)
        if aprovacao is True:
            aprovacao = self.ap(pedido)
        return pedido.autorizar(checkpoint=checkpoint, aprovacao=aprovacao,
                                 snapshot=snap or self.s, agora=agora)

    def cp(self, pedido, **mudancas):
        fatos = mudancas.pop("fatos", self.fatos)
        return self.autoridade.envelope("revogacao", pedido.desafio, fatos, **mudancas)

    def ap(self, pedido, **mudancas):
        fatos = mudancas.pop("fatos", self.fatos)
        return self.autoridade.envelope("autorizacao", pedido.desafio, fatos, **mudancas)

    def recusa(self, codigo, fn, *args, **kwargs):
        with self.assertRaisesRegex(Recusa, "^"+codigo+"$"):
            fn(*args, **kwargs)

    def test_autorizacao_valida_com_piso_duravel_apos_reabertura(self):
        valor = self.avaliar()
        self.assertEqual(valor.revisao_lote, 1)
        self.assertEqual(valor.evidencia_sha256, self.fatos["evidencia_sha256"])
        self.assertEqual(EstadoMigracao(self.pasta).piso("lab-a"), (2, None))
        self.assertEqual(self.rec.relatorio_atual()["estados"], {"elegivel": 1})

    def test_chave_publica_incorreta(self):
        pedido = self.tentativa()
        falso = AutoridadeFixture().envelope("autorizacao", pedido.desafio, self.fatos)
        self.recusa("assinatura_invalida", self.avaliar, pedido, aprovacao=falso)

    def test_autoridade_ou_identificador_desconhecidos(self):
        for campos in ({"autoridade": "lab-outra"}, {"kid": "lab-desconhecido"}):
            with self.subTest(campos=campos):
                pedido = self.tentativa()
                self.recusa("autoridade_indisponivel", self.avaliar, pedido,
                            aprovacao=self.ap(pedido, **campos))

    def test_assinatura_truncada(self):
        pedido = self.tentativa()
        a = self.ap(pedido)
        self.recusa("assinatura_invalida", self.avaliar, pedido,
                    aprovacao=replace(a, assinatura=a.assinatura[:-1]))

    def test_alteracao_dos_fatos_com_a_mesma_assinatura(self):
        for original, alterado in ((b'"anual"', b'"mensal"'), (b'"lab-a"', b'"lab-b"'),
                                    (b'"revisao_lote":1', b'"revisao_lote":2')):
            with self.subTest():
                pedido = self.tentativa()
                a = self.ap(pedido)
                corpo = a.corpo.replace(original, alterado)
                self.assertNotEqual(corpo, a.corpo)
                self.recusa("assinatura_invalida", self.avaliar, pedido,
                            aprovacao=replace(a, corpo=corpo))

    def test_validade_limite_e_desafio_expirado(self):
        pedido = self.tentativa()
        self.recusa("envelope_fora_da_validade", self.avaliar, pedido, agora=AGORA+30,
                    checkpoint=self.cp(pedido, valida_ate=AGORA+31))
        self.recusa("desafio_expirado", self.avaliar, self.tentativa(), agora=AGORA+60)

    def test_instalacao_errada_ou_troca_apos_estado_conhecido(self):
        pedido = self.tentativa()
        novo_fatos = self.fatos | {"instalacao": "lab-outra"}
        self.recusa("instalacao_divergente", self.avaliar, pedido,
                    aprovacao=self.ap(pedido, fatos=novo_fatos))
        troca = self.tentativa(instalacao="lab-outra")
        self.recusa("troca_de_instalacao_pendente", self.avaliar, troca,
                    checkpoint=self.cp(troca, fatos=novo_fatos))

    def test_direitos_plano_e_vigencia_divergentes(self):
        for mudanca, codigo in (
            ({"direitos": ["equipalvo:uso", "administrar"]}, "fatos_invalidos"),
            ({"plano": "mensal"}, "fatos_divergentes"),
            ({"fim": self.fatos["fim"]+1}, "fatos_divergentes"),
            ({"evidencia_sha256": "0"*64}, "fatos_divergentes"),
        ):
            with self.subTest(codigo=codigo):
                pedido = self.tentativa()
                self.recusa(codigo, self.avaliar, pedido,
                            aprovacao=self.ap(pedido, fatos=self.fatos | mudanca))

    def test_decisao_reutilizada_apos_recriar_adaptador(self):
        pedido = self.tentativa()
        self.avaliar(pedido)
        self.recusa("tentativa_reutilizada", self.avaliar, pedido)
        nova = self.tentativa(agora=AGORA+1)
        self.recusa("decisao_reutilizada", self.avaliar, nova, agora=AGORA+1,
                    checkpoint=self.cp(nova, piso_protocolo=2))

    def test_checkpoint_regressivo_e_equivocacao(self):
        pedido = self.tentativa()
        futuro = self.fatos | {"revisao_lote": 2, "revisao_remota": 2}
        self.recusa("fatos_divergentes", self.avaliar, pedido, checkpoint=self.cp(pedido, fatos=futuro))
        nova = self.tentativa()
        self.recusa("checkpoint_regressivo", self.avaliar, nova)
        igual = self.tentativa()
        divergente = futuro | {"evidencia_sha256": "f"*64}
        self.recusa("checkpoint_conflitante", self.avaliar, igual,
                    checkpoint=self.cp(igual, fatos=divergente))

    def test_revogacao_persiste_sem_aprovacao_e_vence_checkpoint_ativo(self):
        self.avaliar()
        pedido = self.tentativa(agora=AGORA+1)
        self.recusa("licenca_bloqueada", self.avaliar, pedido, agora=AGORA+1, aprovacao=None,
                    checkpoint=self.cp(pedido, estado="revogada", piso_protocolo=2))
        self.assertEqual(EstadoMigracao(self.pasta).piso("lab-a"), (2, "revogada"))
        nova = self.tentativa(agora=AGORA+100)
        self.recusa("licenca_bloqueada", self.avaliar, nova, agora=AGORA+100,
                    checkpoint=self.cp(nova, piso_protocolo=2), aprovacao=None)

    def test_backup_antigo_exige_novo_checkpoint_e_recebe_revogacao(self):
        self.avaliar()
        backup = self.raiz / "copia-sintetica.sqlite3"
        origem = self.pasta / "autorizacao-v2-lab.sqlite3"
        with closing(sqlite3.connect(origem)) as de, closing(sqlite3.connect(backup)) as para:
            de.backup(para)
        anterior = self.tentativa(agora=AGORA+1)
        cp_antigo = self.cp(anterior, piso_protocolo=2)
        ap_antiga = self.ap(anterior, decisao="lab-decisao-antiga")
        noticia = self.tentativa(agora=AGORA+2)
        self.recusa("licenca_bloqueada", self.avaliar, noticia, agora=AGORA+2,
                    checkpoint=self.cp(noticia, estado="revogada", piso_protocolo=2))
        # A restauração simula voltar o banco inteiro. O arquivo privado mantém a DACL original.
        origem.write_bytes(backup.read_bytes())
        self.assertEqual(EstadoMigracao(self.pasta).piso("lab-a"), (2, None))
        self.recusa("autoridade_indisponivel", self.avaliar, checkpoint=None, aprovacao=ap_antiga)
        self.recusa("desafio_divergente", self.avaliar, self.tentativa(agora=AGORA+3),
                    checkpoint=cp_antigo, aprovacao=ap_antiga, agora=AGORA+3)
        recuperada = self.tentativa(agora=AGORA+3)
        self.recusa("licenca_bloqueada", self.avaliar, recuperada, agora=AGORA+3, aprovacao=None,
                    checkpoint=self.cp(recuperada, estado="revogada", piso_protocolo=2))
        self.assertEqual(EstadoMigracao(self.pasta).piso("lab-a"), (2, "revogada"))

    def test_piso_nao_retrocede_e_hmac_nao_tem_rota(self):
        self.avaliar()
        self.recusa("piso_regressivo", self.avaliar)
        pedido = self.tentativa()
        self.recusa("protocolo_invalido", self.avaliar, pedido, checkpoint=self.cp(pedido, piso_protocolo=2),
                    aprovacao=self.ap(pedido, protocolo=1))
        self.assertEqual(self.estado.piso("lab-a"), (2, None))

    def test_ausencia_de_aprovacao_ou_snapshot_nao_promove(self):
        self.recusa("autoridade_indisponivel", self.avaliar, aprovacao=None)
        self.recusa("autoridade_indisponivel", self.avaliar, checkpoint=None)
        sem = replace(self.s, autenticado_na_simulacao=False)
        self.recusa("evidencia_desatualizada", self.avaliar, snap=sem)

    def test_evidencia_alterada_e_frescor_exato(self):
        antigo = self.h.ler_ativos()[0]
        self.h.atualizar(antigo, emissao="2026-02-01")
        self.recusa("evidencia_desatualizada", self.avaliar)
        self.h.atualizar(dict(antigo, emissao="2026-02-01"), emissao=antigo["emissao"])
        self.recusa("evidencia_desatualizada", self.avaliar, agora=AGORA+IDADE_MAXIMA)

    def test_decisao_ed25519_nao_promove_lote_pendente(self):
        self.fatos = self._reconciliar(self.s, rev=2, aprovar=False)
        self.recusa("candidato_indisponivel", self.avaliar)

    def test_rejeita_campos_extras_json_ambiguo_e_formato_desconhecido(self):
        for codigo, mutacao in (
            ("dominio_invalido", lambda b: b[:-1]+b',"z":true}'),
            ("chave_json_duplicada", lambda b: b[:-1]+b',"protocolo":2}'),
            ("canonico_divergente", lambda b: b" "+b),
            ("numero_invalido", lambda b: b.replace(b'"protocolo":2', b'"protocolo":2.0')),
            ("protocolo_invalido", lambda b: b.replace(b'"protocolo":2', b'"protocolo":3')),
        ):
            with self.subTest(codigo=codigo):
                pedido = self.tentativa()
                novo = self.autoridade.assinar(mutacao(self.ap(pedido).corpo), "autorizacao")
                self.recusa(codigo, self.avaliar, pedido, aprovacao=novo)

    def test_separacao_de_dominios_inclusive_com_mesma_chave_de_teste(self):
        pedido = self.tentativa()
        corpo = self.ap(pedido).corpo
        assinatura_dominio_errado = self.autoridade.assinar(corpo, "autorizacao", dominio="licenca")
        self.recusa("assinatura_invalida", self.avaliar, pedido, aprovacao=assinatura_dominio_errado)
        licenca = self.autoridade.envelope("licenca", pedido.desafio, self.fatos)
        doc = self.verificador.verificar(licenca, tipo="licenca", agora=AGORA,
                                        instalacao="lab-instalacao")
        self.assertEqual(doc["tipo"], "licenca")
        self.recusa("dominio_invalido", self.avaliar, self.tentativa(), aprovacao=licenca)
        chaves = self.autoridade.publicas()
        chaves["licenca", _AUTORIDADE, "lab-licenca"] = chaves["autorizacao", _AUTORIDADE, "lab-autorizacao"]
        self.recusa("chave_compartilhada_entre_dominios", Verificador, chaves)

    def test_checkpoint_substituido_entre_verificacao_e_consumo(self):
        pedido = self.tentativa()
        bloqueio = self.tentativa()
        consumir = EstadoMigracao._consumir_autorizacao_verificada

        def intercalar(estado, cp, autorizacao):
            self.recusa("licenca_bloqueada", self.avaliar, bloqueio, aprovacao=None,
                        checkpoint=self.cp(bloqueio, estado="excluida"))
            consumir(estado, cp, autorizacao)

        with patch.object(EstadoMigracao, "_consumir_autorizacao_verificada", intercalar):
            self.recusa("licenca_bloqueada", self.avaliar, pedido)

    def test_bloqueio_persistido_e_aplicado_em_outro_processo(self):
        pedido = self.tentativa()
        self.recusa("licenca_bloqueada", self.avaliar, pedido, aprovacao=None,
                    checkpoint=self.cp(pedido, estado="revogada", piso_protocolo=2))
        codigo = """
import json, sys
from pathlib import Path
from src.core.historico_licencas import HistoricoLicencas
from tools.reconciliacao.armazenamento import ReconciliacaoLaboratorio
from tools.reconciliacao.fixtures import AGORA, remoto, snapshot
from tools.autorizacao_v2.adaptador import AdaptadorMigracao
from tools.autorizacao_v2.estado import EstadoMigracao
from tools.autorizacao_v2.protocolo import Envelope, Recusa, Verificador

area = Path(sys.argv[1])
dados = json.loads(sys.stdin.readline())
v = Verificador({tuple(k): bytes.fromhex(val) for k, val in dados})
pedido = AdaptadorMigracao(v, EstadoMigracao(area / "estado"),
                           ReconciliacaoLaboratorio(area / "derivada"),
                           HistoricoLicencas(area / "historico"),
                           instalacao="lab-instalacao").iniciar("lab-a", agora=AGORA+1)
print(pedido.desafio.nonce, flush=True)
corpo, assinatura = json.loads(sys.stdin.readline())
try:
    pedido.autorizar(checkpoint=Envelope(bytes.fromhex(corpo), bytes.fromhex(assinatura)),
                     aprovacao=None, snapshot=snapshot(remoto()), agora=AGORA+1)
except Recusa as e:
    print(str(e))
else:
    raise SystemExit(3)
"""
        # O subprocesso recebe somente chaves públicas. O pai assina um
        # checkpoint ATIVO corrente para demonstrar que o bloqueio salvo vence.
        # A nonce é emitida por outro processo e usada só nesta tentativa.
        from tools.autorizacao_v2.adaptador import Desafio

        cmd = [sys.executable, "-B", "-c", codigo, str(self.raiz)]
        publicas = [(k, v.hex()) for k, v in self.autoridade.publicas().items()]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as p:
            try:
                p.stdin.write(json.dumps(publicas)+"\n")
                p.stdin.flush()
                # O timeout também se aplica à primeira leitura do pipe.
                with ThreadPoolExecutor() as pool:
                    nonce = pool.submit(p.stdout.readline)
                    try:
                        nonce_texto = nonce.result(15).strip()
                    except TimeoutError:
                        p.kill()
                        raise
                self.assertEqual(len(nonce_texto), 64)
                d = Desafio("lab-a", "lab-instalacao", AGORA+1, nonce_texto)
                cp_atual = self.autoridade.envelope("revogacao", d, self.fatos, piso_protocolo=2)
                p.stdin.write(json.dumps([cp_atual.corpo.hex(), cp_atual.assinatura.hex()])+"\n")
                p.stdin.flush()
                stdout, stderr = p.communicate(timeout=15)
                self.assertEqual((p.returncode, stdout.strip(), stderr), (0, "licenca_bloqueada", ""))
            finally:
                if p.poll() is None:
                    p.kill()


if __name__ == "__main__":
    unittest.main()
