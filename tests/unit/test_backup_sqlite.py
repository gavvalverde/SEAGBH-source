"""Regressão offline: bancos sintéticos, sem Database, GUI ou serviços externos."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import errno
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import UUID

from src.core import backup_sqlite as servico
from src.core.barreira_sqlite import adquirir_manutencao, ErroBarreira
from src.core.conexao_sqlite_protegida import abrir_conexao_operacional


DDL = """
CREATE TABLE equipamentos (
 id INTEGER PRIMARY KEY, codigo_barras TEXT UNIQUE NOT NULL, nome TEXT NOT NULL,
 descricao TEXT, localizacao TEXT, data_cadastro TEXT NOT NULL);
CREATE TABLE eventos (
 id INTEGER PRIMARY KEY, nome_evento TEXT NOT NULL, local_evento TEXT,
 responsavel TEXT NOT NULL, data_inicio TEXT NOT NULL, data_fim TEXT NOT NULL,
 status TEXT NOT NULL, notas TEXT);
CREATE TABLE movimentacoes (
 id INTEGER PRIMARY KEY, evento_id INTEGER NOT NULL REFERENCES eventos(id),
 equipamento_id INTEGER NOT NULL REFERENCES equipamentos(id),
 data_movimentacao TEXT NOT NULL, tipo TEXT);
CREATE TABLE manutencao (
 id INTEGER PRIMARY KEY, equipamento_id INTEGER NOT NULL REFERENCES equipamentos(id),
 data_saida TEXT NOT NULL, local_manutencao TEXT NOT NULL, status TEXT NOT NULL);
CREATE TABLE auditoria (
 id INTEGER PRIMARY KEY, tabela TEXT NOT NULL, item_id INTEGER NOT NULL,
 acao TEXT NOT NULL, detalhes TEXT, data TEXT NOT NULL, usuario TEXT);
CREATE TABLE futuro (id INTEGER PRIMARY KEY REFERENCES equipamentos(id), payload BLOB);
CREATE INDEX idx_futuro ON futuro(payload);
CREATE VIEW equipamentos_nomes AS SELECT id, nome FROM equipamentos;
CREATE TRIGGER auditar_futuro AFTER INSERT ON futuro BEGIN
 INSERT INTO auditoria(tabela,item_id,acao,data) VALUES('futuro',NEW.id,'inserir','2026-01-01');
END;
INSERT INTO equipamentos VALUES(1,'COD-1','Sintetico',NULL,NULL,'2026-01-01');
INSERT INTO eventos VALUES(1,'Evento','Sala','Teste','2026-01-01','2026-01-02','Agendado','');
INSERT INTO movimentacoes VALUES(1,1,1,'2026-01-01','saida');
INSERT INTO manutencao VALUES(1,1,'2026-01-01','Oficina','Em manutenção');
INSERT INTO futuro VALUES(1,X'010203');
"""


def sha(caminho):
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


class BackupSQLite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="seagbh-backup-test-")
        self.addCleanup(self.tmp.cleanup)
        self.raiz = Path(self.tmp.name).resolve()
        self.origem = self.raiz / "origem # sintética.db"
        self.pasta = self.raiz / "backups"
        self.pasta.mkdir()
        self.conn = sqlite3.connect(self.origem, timeout=0.01)
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(DDL)
        self.conn.commit()

    def criar(self, **kwargs):
        return servico.criar_backup(backend="sqlite", origem=self.origem,
                                   pasta=self.pasta, **kwargs)

    def arquivos(self):
        return sorted(p for p in self.pasta.iterdir() if p.suffix == ".db")

    def assert_sem_staging(self):
        self.assertFalse(any(p.name.startswith(".seagbh") for p in self.pasta.iterdir()))

    def assert_erro(self, codigo, chamada):
        with self.assertRaises(servico.ErroBackup) as contexto:
            chamada()
        self.assertEqual(contexto.exception.codigo, codigo)
        return contexto.exception

    def _manutencao(self):
        return adquirir_manutencao(backend="sqlite", banco=self.origem)

    def _assert_manutencao_bloqueada(self):
        with self.assertRaises(ErroBarreira) as contexto:
            with self._manutencao():
                pass
        self.assertEqual(contexto.exception.codigo, "ocupado")


    def _artefato_semantico(self, nome, *, ddl=None, dados=""):
        caminho = self.raiz / (nome + ".db")
        if ddl is None:
            ddl = (DDL.split("CREATE TABLE futuro")[0]
                   .replace("local_evento TEXT,", "local_evento TEXT NOT NULL,")
                   .replace("REFERENCES eventos(id),", "REFERENCES eventos(id) ON DELETE CASCADE,")
                   .replace("equipamento_id INTEGER NOT NULL REFERENCES equipamentos(id),\n data_movimentacao",
                            "equipamento_id INTEGER NOT NULL REFERENCES equipamentos(id) ON DELETE CASCADE,\n data_movimentacao"))
        with closing(sqlite3.connect(caminho)) as conn:
            conn.executescript(ddl)
            conn.executescript("""
                INSERT INTO equipamentos VALUES(1,'EQ','Sintetico',NULL,NULL,'01/01/2000');
                INSERT INTO eventos VALUES(1,'Evento','Sala','Equipe','01/01/2000','02/01/2000','Agendado','');
            """ + dados)
            conn.commit()
        return caminho

    def _validar_semantica(self, caminho, **kwargs):
        return servico.validar_backup(backend="sqlite", caminho=caminho,
                                     diagnosticar_semantica=True, **kwargs)

    def test_semantica_opt_in_reconhece_snapshot_sem_modificar(self):
        caminho = self._artefato_semantico("reconhecido", dados="""
            INSERT INTO movimentacoes VALUES(1,1,1,'01/01/2000','saida');
            INSERT INTO movimentacoes VALUES(2,1,1,'02/01/2000','retorno');
            UPDATE eventos SET status='Concluído';
            INSERT INTO manutencao VALUES(1,1,'03/01/2000','Oficina','Em manutenção');
        """)
        antes = sha(caminho)
        basica = servico.validar_backup(backend="sqlite", caminho=caminho)
        resultado = self._validar_semantica(caminho)
        diag = resultado.diagnostico_semantico
        self.assertIsNone(basica.diagnostico_semantico)
        self.assertEqual(diag.esquema.estado, servico.EstadoEsquema.ESTRUTURA_RECONHECIDA)
        self.assertTrue(diag.negocio_avaliado)
        self.assertEqual(diag.achados_negocio, ())
        self.assertFalse(diag.compatibilidade_comprovada)
        self.assertEqual(resultado.sha256, antes)
        self.assertEqual(sha(caminho), antes)
        self.assertFalse(any(Path(str(caminho) + s).exists() for s in ("-wal", "-shm", "-journal")))

    def test_semantica_fk_ausente_e_orfao_passam_validacao_basica(self):
        ddl = (DDL.split("CREATE TABLE futuro")[0]
               .replace("local_evento TEXT,", "local_evento TEXT NOT NULL,")
               .replace("REFERENCES eventos(id)", ""))
        caminho = self._artefato_semantico("orfao", ddl=ddl, dados="""
            INSERT INTO movimentacoes VALUES(1,999,1,'01/01/2000','saida');
        """)
        basica = servico.validar_backup(backend="sqlite", caminho=caminho)
        resultado = self._validar_semantica(caminho)
        self.assertTrue(basica.integridade_fisica)
        self.assertTrue(basica.integridade_referencial)
        diag = resultado.diagnostico_semantico
        self.assertEqual(diag.esquema.estado, servico.EstadoEsquema.INCOMPATIVEL)
        codigos = {a.codigo for a in diag.esquema.achados}
        self.assertIn("chaves_estrangeiras_incompativeis", codigos)
        self.assertIn("referencia_logica_invalida", codigos)
        self.assertFalse(diag.negocio_avaliado)
        self.assertFalse(diag.compatibilidade_comprovada)

    def test_semantica_tipo_nulo_detectado_sem_reparar(self):
        caminho = self._artefato_semantico("nulo", dados="""
            INSERT INTO movimentacoes VALUES(1,1,1,'01/01/2000',NULL);
        """)
        antes = sha(caminho)
        diag = self._validar_semantica(caminho).diagnostico_semantico
        self.assertEqual(diag.esquema.estado, servico.EstadoEsquema.INCOMPATIVEL)
        self.assertIn("tipo_movimentacao_invalido", {a.codigo for a in diag.esquema.achados})
        self.assertFalse(diag.negocio_avaliado)
        self.assertEqual(sha(caminho), antes)

    def test_semantica_invariantes_de_estoque(self):
        casos = {
            "saida_dupla": ("INSERT INTO movimentacoes VALUES(1,1,1,'D','saida'),(2,1,1,'D','saida');",
                           "pares_movimentacao_invalidos"),
            "retorno_sem_saida": ("INSERT INTO movimentacoes VALUES(1,1,1,'D','retorno');",
                                 "pares_movimentacao_invalidos"),
            "retorno_antes_saida": ("INSERT INTO movimentacoes VALUES(1,1,1,'D','retorno'),(2,1,1,'D','saida');",
                                  "pares_movimentacao_invalidos"),
            "retorno_duplo": ("INSERT INTO movimentacoes VALUES(1,1,1,'D','saida'),(2,1,1,'D','retorno'),(3,1,1,'D','retorno');",
                             "pares_movimentacao_invalidos"),
            "concluido_pendente": ("INSERT INTO movimentacoes VALUES(1,1,1,'D','saida'); UPDATE eventos SET status='Concluído';",
                                  "pares_movimentacao_invalidos"),
            "estado_desconhecido": ("INSERT INTO movimentacoes VALUES(1,1,1,'D','saida'); UPDATE eventos SET status='Desconhecido';",
                                   "pares_movimentacao_invalidos"),
            "duas_saidas": ("INSERT INTO eventos SELECT 2,nome_evento,local_evento,responsavel,data_inicio,data_fim,status,notas FROM eventos; "
                           "INSERT INTO movimentacoes VALUES(1,1,1,'D','saida'),(2,2,1,'D','saida');",
                           "ocupacao_simultanea"),
            "manutencao_e_saida": ("INSERT INTO movimentacoes VALUES(1,1,1,'D','saida'); "
                                  "INSERT INTO manutencao VALUES(1,1,'D','Oficina','Em manutenção');",
                                  "ocupacao_simultanea"),
            "duas_manutencoes": ("INSERT INTO manutencao VALUES(1,1,'D','Oficina','Em manutenção'),(2,1,'D','Outra','Em manutenção');",
                                 "ocupacao_simultanea"),
        }
        for nome, (dados, codigo) in casos.items():
            with self.subTest(nome=nome):
                caminho = self._artefato_semantico(nome, dados=dados)
                antes = sha(caminho)
                resultado = self._validar_semantica(caminho)
                diag = resultado.diagnostico_semantico
                self.assertTrue(resultado.integridade_fisica)
                self.assertTrue(resultado.integridade_referencial)
                self.assertEqual(diag.esquema.estado, servico.EstadoEsquema.ESTRUTURA_RECONHECIDA)
                self.assertTrue(diag.negocio_avaliado)
                self.assertIn(codigo, diag.achados_negocio)
                self.assertFalse(diag.compatibilidade_comprovada)
                self.assertEqual(sha(caminho), antes)

    def test_semantica_objeto_extra_nao_prova_compatibilidade(self):
        caminho = self._artefato_semantico("extra", dados="CREATE TABLE extra(id INTEGER);")
        diag = self._validar_semantica(caminho).diagnostico_semantico
        self.assertEqual(diag.esquema.estado, servico.EstadoEsquema.NAO_COMPROVADO)
        self.assertFalse(diag.negocio_avaliado)
        self.assertFalse(diag.compatibilidade_comprovada)
        self.assertEqual(diag.achados_negocio, ())

    def test_semantica_cancelamento_durante_diagnostico(self):
        caminho = self._artefato_semantico("cancelado")
        antes = sha(caminho)
        cancelar = False
        real = servico.diagnosticar_esquema
        def diagnosticar(conn):
            nonlocal cancelar
            self.assertTrue(conn.in_transaction)
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone(), (1,))
            self.assertEqual(conn.execute("PRAGMA trusted_schema").fetchone(), (0,))
            resultado = real(conn)
            cancelar = True
            return resultado
        with patch.object(servico, "diagnosticar_esquema", side_effect=diagnosticar):
            self.assert_erro("cancelado", lambda: self._validar_semantica(caminho, cancelar=lambda: cancelar))
        self.assertEqual(sha(caminho), antes)

    def test_semantica_falha_de_diagnostico_normalizada(self):
        caminho = self._artefato_semantico("erro")
        with patch.object(servico, "diagnosticar_esquema", side_effect=servico.ErroDiagnosticoEsquema("conteudo_sintetico")):
            erro = self.assert_erro("diagnostico_semantico_falhou", lambda: self._validar_semantica(caminho))
        self.assertNotIn("conteudo_sintetico", str(erro))

    def test_semantica_argumento_explicito_e_backup_resgate_preservado(self):
        with patch.object(servico, "_abrir_leitura") as abrir:
            self.assert_erro("modo_semantico_invalido", lambda: servico.validar_backup(
                backend="sqlite", caminho=self.origem, diagnosticar_semantica=1))
        abrir.assert_not_called()
        resultado = self.criar(manter=None)
        self.assertIsNone(resultado.validacao.diagnostico_semantico)
        diag = self._validar_semantica(resultado.caminho).diagnostico_semantico
        self.assertFalse(diag.compatibilidade_comprovada)
        self.assertTrue(resultado.caminho.is_file())

    def test_backup_preserva_conteudo_tabelas_indices_views_triggers(self):
        antes = sha(self.origem)
        resultado = self.criar()
        with closing(sqlite3.connect(resultado.caminho)) as copia:
            self.assertEqual(list(self.conn.iterdump()), list(copia.iterdump()))
            self.assertEqual(copia.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(copia.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(sha(self.origem), antes)
        self.assertEqual(resultado.sha256, sha(resultado.caminho))
        self.assertEqual(resultado.tamanho, resultado.caminho.stat().st_size)
        self.assertTrue(resultado.validacao.independente)
        self.assertTrue(resultado.validacao.esquema_reconhecido)
        self.assertTrue(resultado.validacao.integridade_fisica)
        self.assertTrue(resultado.validacao.integridade_referencial)
        self.assertEqual(resultado.criado_em.tzinfo, timezone.utc)
        self.assertEqual(resultado.retencao.avisos, ())
        self.assertEqual(resultado.avisos, ())
        self.assert_sem_staging()

    def test_validacao_publica_de_artefato_fechado(self):
        resultado = self.criar(manter=None)
        validacao = servico.validar_backup(backend="sqlite", caminho=resultado.caminho)
        self.assertEqual(validacao, resultado.validacao)
        self.assertIsNone(resultado.retencao)

    def test_backup_legado_nao_adquire_barreira(self):
        with self._manutencao():
            resultado = self.criar()
        self.assertTrue(resultado.caminho.is_file())

    def test_manutencao_recusa_backup_protegido_antes_do_catalogo_e_da_abertura(self):
        with self._manutencao(), patch.object(servico, "_exclusao") as catalogo, \
             patch.object(servico, "_abrir_leitura") as abrir:
            erro = self.assert_erro("barreira_ocupado", lambda: self.criar(protegido=True))
        self.assertEqual(erro.fase, "barreira")
        catalogo.assert_not_called()
        abrir.assert_not_called()
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_backup_protegido_adquire_na_ordem_e_libera_apos_fechar_a_origem(self):
        catalogo_real, abrir_real, validar_real = servico._exclusao, servico._abrir_leitura, servico._validar

        def catalogo(*args):
            self._assert_manutencao_bloqueada()
            return catalogo_real(*args)

        def abrir(caminho):
            if caminho == self.origem:
                self.assertTrue((self.pasta / ".seagbh-backup.lock").is_file())
                self._assert_manutencao_bloqueada()
            return abrir_real(caminho)

        def validar(*args):
            with self._manutencao():
                return validar_real(*args)

        with patch.object(servico, "_exclusao", side_effect=catalogo), \
             patch.object(servico, "_abrir_leitura", side_effect=abrir), \
             patch.object(servico, "_validar", side_effect=validar):
            resultado = self.criar(protegido=True, progresso=lambda *_: self._assert_manutencao_bloqueada())
        self.assertTrue(resultado.validacao.independente)
        self.assert_sem_staging()

    def test_catalogo_ocupado_libera_barreira_sem_abrir_origem(self):
        lock = self.pasta / ".seagbh-backup.lock"
        lock.touch()
        with patch.object(servico, "_abrir_leitura") as abrir:
            self.assert_erro("pasta_ocupada", lambda: self.criar(protegido=True))
        abrir.assert_not_called()
        with self._manutencao():
            self.assertTrue(lock.is_file())

    def test_backup_protegido_concorrente_com_leitor_e_escritor_cooperativos_no_wal(self):
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("CREATE TABLE volume (bloco BLOB)")
        self.conn.executemany("INSERT INTO volume VALUES(?)", [(b"x" * 4096,)] * 20)
        self.conn.commit()
        iniciar, escritor_pronto, continuar = (threading.Event() for _ in range(3))
        falhas = []

        def escrever():
            try:
                if not iniciar.wait(5):
                    raise TimeoutError("snapshot não iniciou")
                with abrir_conexao_operacional(banco=self.origem) as escritor:
                    escritor.executar("PRAGMA foreign_keys=ON")
                    escritor.executar("INSERT INTO equipamentos VALUES(2,'COD-2','Segundo',NULL,NULL,'2026-01-01')")
                    escritor.executar("INSERT INTO futuro VALUES(2,X'04')")
                    escritor.commit()
                    escritor.executar("INSERT INTO equipamentos VALUES(3,'COD-3','Pendente',NULL,NULL,'2026-01-01')")
                    escritor_pronto.set()
                    if not continuar.wait(8):
                        raise TimeoutError("snapshot não concluiu")
                    escritor.rollback()
            except Exception as exc:
                falhas.append(exc)
                escritor_pronto.set()

        def avancar(restantes, _total):
            if restantes > 0 and not iniciar.is_set():
                iniciar.set()
                self.assertTrue(escritor_pronto.wait(5))
                self.assertEqual(falhas, [])

        worker = threading.Thread(target=escrever)
        worker.start()
        try:
            with abrir_conexao_operacional(banco=self.origem) as leitor:
                leitor.executar("BEGIN")
                self.assertEqual(leitor.executar("SELECT id FROM equipamentos"), [(1,)])
                resultado = self.criar(protegido=True, paginas=1, progresso=avancar, prazo=10)
                self.assertEqual(leitor.executar("SELECT id FROM equipamentos"), [(1,)])
                self.assertTrue(escritor_pronto.is_set())
                with closing(sqlite3.connect(resultado.caminho)) as copia:
                    self.assertEqual(copia.execute("SELECT id FROM equipamentos ORDER BY id").fetchall(), [(1,), (2,)])
                    self.assertEqual(copia.execute("SELECT id FROM futuro ORDER BY id").fetchall(), [(1,), (2,)])
                    self.assertEqual(copia.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            iniciar.set()
            continuar.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(falhas, [])
        with self._manutencao():
            self.assertTrue(resultado.validacao.independente)

    def test_backup_protegido_libera_barreira_em_falha_de_abertura_api_e_cancelamento(self):
        def falhar(*_):
            raise sqlite3.OperationalError("falha sintética dentro da Backup API")

        with patch.object(servico, "_abrir_leitura", side_effect=sqlite3.OperationalError("falha sintética")):
            erro = self.assert_erro("operacao_falhou", lambda: self.criar(protegido=True))
        self.assertEqual(erro.fase, "snapshot")
        with self._manutencao():
            self.assertEqual(list(self.pasta.iterdir()), [])

        self.assert_erro("operacao_falhou", lambda: self.criar(protegido=True, paginas=1, progresso=falhar))
        with self._manutencao():
            self.assertEqual(list(self.pasta.iterdir()), [])

        cancelar = threading.Event()
        self.assert_erro("cancelado", lambda: self.criar(protegido=True, paginas=1,
            cancelar=cancelar.is_set, progresso=lambda *_: cancelar.set()))
        self.assertTrue(cancelar.is_set())
        with self._manutencao():
            self.assertEqual(list(self.pasta.iterdir()), [])

    def test_falha_no_fechamento_preserva_barreira_ate_fechar_na_thread_dona(self):
        fonte = servico._abrir_leitura(self.origem)
        self.addCleanup(fonte.close)
        tentativas = []

        class Origem:
            backup = fonte.backup

            def close(origem):
                tentativas.append(threading.get_ident())
                self._assert_manutencao_bloqueada()
                if len(tentativas) == 1:
                    raise sqlite3.OperationalError("falha sintética antes do fechamento")
                fonte.close()

        with patch.object(servico, "_abrir_leitura", return_value=Origem()):
            with self.assertRaises(servico.FechamentoOrigemPendente) as contexto:
                self.criar(protegido=True)
        try:
            self.assertEqual(list(self.pasta.iterdir()), [])
            self._assert_manutencao_bloqueada()
            self.assertEqual(tentativas, [threading.get_ident()])
            self.assertEqual(fonte.execute("SELECT 1").fetchone(), (1,))
        finally:
            contexto.exception.fechar()
        with self.assertRaises(sqlite3.ProgrammingError):
            fonte.execute("SELECT 1")
        with self._manutencao():
            self.assertEqual(tentativas, [threading.get_ident()] * 2)

    def test_falha_na_publicacao_protegida_preserva_backup_anterior(self):
        anterior = self.criar(protegido=True, manter=None)
        hash_anterior = sha(anterior.caminho)
        with patch.object(servico.os, "link", side_effect=PermissionError("falha sintética")):
            erro = self.assert_erro("operacao_falhou", lambda: self.criar(protegido=True, manter=1))
        self.assertEqual(erro.fase, "publicacao")
        self.assertEqual(self.arquivos(), [anterior.caminho])
        self.assertEqual(sha(anterior.caminho), hash_anterior)
        self.assert_sem_staging()
        with self._manutencao():
            self.assertTrue(anterior.validacao.independente)

    def test_wal_com_leitor_antigo_checkpoint_ocupado_e_commits(self):
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA wal_autocheckpoint=0")
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with closing(sqlite3.connect(self.origem)) as leitor:
            leitor.execute("BEGIN")
            leitor.execute("SELECT COUNT(*) FROM equipamentos").fetchone()
            self.conn.execute("INSERT INTO equipamentos VALUES(2,'COD-2','Segundo',NULL,NULL,'2026-01-01')")
            self.conn.commit()
            self.conn.execute("PRAGMA busy_timeout=1")
            checkpoint = self.conn.execute("PRAGMA wal_checkpoint(FULL)").fetchone()
            self.assertEqual(checkpoint[0], 1)
            self.assertGreater(checkpoint[1], checkpoint[2])
            resultado = self.criar()
            self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            self.assertTrue(Path(str(self.origem) + "-wal").exists())
            with closing(sqlite3.connect(resultado.caminho)) as copia:
                self.assertEqual(copia.execute("SELECT COUNT(*) FROM equipamentos").fetchone(), (2,))
            leitor.rollback()
        self.assertEqual(resultado.caminho.read_bytes()[18:20], b"\x01\x01")
        for sufixo in ("-wal", "-shm", "-journal"):
            self.assertFalse(Path(str(resultado.caminho) + sufixo).exists())

    def test_escrita_concorrente_controlada_durante_snapshot(self):
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("CREATE TABLE volume (id INTEGER PRIMARY KEY, bloco BLOB)")
        self.conn.executemany("INSERT INTO volume(bloco) VALUES(?)", [(b"x" * 2048,)] * 100)
        self.conn.commit()
        iniciar = threading.Event()
        concluido = threading.Event()
        falhas = []

        def escrever():
            try:
                if not iniciar.wait(3):
                    raise TimeoutError("barreira não liberada")
                with closing(sqlite3.connect(self.origem, timeout=1)) as conn:
                    conn.execute("PRAGMA foreign_keys=ON")
                    with conn:
                        conn.execute("INSERT INTO equipamentos VALUES(2,'COD-2','Segundo',NULL,NULL,'2026-01-01')")
                        conn.execute("INSERT INTO futuro VALUES(2,X'04')")
            except Exception as exc:
                falhas.append(exc)
            finally:
                concluido.set()

        worker = threading.Thread(target=escrever, daemon=True)
        worker.start()

        def progresso(restantes, total):
            if restantes > 0 and not iniciar.is_set():
                iniciar.set()
                if not concluido.wait(3):
                    raise TimeoutError("escritor bloqueado")

        try:
            resultado = self.criar(paginas=1, progresso=progresso, prazo=5)
        finally:
            iniciar.set()
            worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(falhas, [])
        self.assertTrue(concluido.is_set())
        with closing(sqlite3.connect(resultado.caminho)) as copia:
            self.assertEqual(copia.execute("SELECT COUNT(*) FROM equipamentos").fetchone(), (2,))
            self.assertEqual(copia.execute("SELECT COUNT(*) FROM futuro").fetchone(), (2,))
            self.assertEqual(copia.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_orfaos_reprovam_sem_publicar_mesmo_com_integridade_fisica(self):
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute("INSERT INTO manutencao VALUES(2,999,'2026-01-01','Teste','Aberto')")
        self.conn.commit()
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assert_erro("integridade_referencial", self.criar)
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_origem_inexistente_nao_cria_banco(self):
        caminho = self.raiz / "ausente.db"
        self.assert_erro("caminho_invalido", lambda: servico.criar_backup(
            backend="sqlite", origem=caminho, pasta=self.pasta))
        self.assertFalse(caminho.exists())

    def test_origem_corrompida_nao_publica(self):
        invalido = self.raiz / "invalido.db"
        invalido.write_bytes(b"nao e sqlite")
        with self.assertRaises(servico.ErroBackup):
            servico.criar_backup(backend="sqlite", origem=invalido, pasta=self.pasta)
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_banco_vazio_nao_e_esquema_reconhecido(self):
        vazio = self.raiz / "vazio.db"
        with closing(sqlite3.connect(vazio)) as conn:
            conn.execute("CREATE TABLE outra (id INTEGER PRIMARY KEY)")
        self.assert_erro("esquema_nao_reconhecido", lambda: servico.criar_backup(
            backend="sqlite", origem=vazio, pasta=self.pasta))
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_coluna_obrigatoria_ausente_reprova(self):
        self.conn.execute("ALTER TABLE auditoria RENAME COLUMN acao TO outra")
        self.conn.commit()
        self.assert_erro("esquema_nao_reconhecido", self.criar)

    def test_id_sem_chave_primaria_reprova(self):
        self.conn.execute("DROP TABLE manutencao")
        self.conn.execute("CREATE TABLE manutencao(id, equipamento_id, data_saida, local_manutencao, status)")
        self.conn.commit()
        self.assert_erro("esquema_nao_reconhecido", self.criar)

    def test_validacao_rejeita_cabecalho_corrompido(self):
        resultado = self.criar()
        with resultado.caminho.open("r+b") as arquivo:
            arquivo.write(b"invalido")
        self.assert_erro("arquivo_nao_independente", lambda: servico.validar_backup(
            backend="sqlite", caminho=resultado.caminho))

    def test_integrity_check_detecta_pagina_corrompida(self):
        resultado = self.criar()
        with resultado.caminho.open("r+b") as arquivo:
            arquivo.seek(100)
            arquivo.write(b"\xff" * 100)
        with self.assertRaises(servico.ErroBackup) as erro:
            servico.validar_backup(backend="sqlite", caminho=resultado.caminho)
        self.assertIn(erro.exception.codigo, {"sqlite_invalido", "integridade_fisica"})

    def test_validacao_rejeita_sidecar_sem_apagar(self):
        resultado = self.criar()
        sidecar = Path(str(resultado.caminho) + "-wal")
        sidecar.write_bytes(b"incompleto")
        self.assert_erro("sidecar_presente", lambda: servico.validar_backup(
            backend="sqlite", caminho=resultado.caminho))
        self.assertEqual(sidecar.read_bytes(), b"incompleto")

    def test_destino_inexistente_ou_arquivo_reprovado(self):
        for pasta in (self.raiz / "ausente", self.origem):
            with self.subTest(pasta=pasta.name), self.assertRaises(servico.ErroBackup):
                servico.criar_backup(backend="sqlite", origem=self.origem, pasta=pasta)

    def test_caminhos_relativos_e_parent_traversal_reprovados(self):
        for caminho in (Path("relativo.db"), self.raiz / ".." / self.raiz.name / self.origem.name):
            with self.subTest(caminho=str(caminho)):
                self.assert_erro("caminho_inseguro", lambda: servico.criar_backup(
                    backend="sqlite", origem=caminho, pasta=self.pasta))

    def test_origem_na_pasta_de_backups_recusada(self):
        self.assert_erro("origem_na_pasta_de_backups", lambda: servico.criar_backup(
            backend="sqlite", origem=self.origem, pasta=self.raiz))

    def test_origem_em_subdiretorios_de_backups_recusada_sem_alteracoes(self):
        self.criar(manter=None)
        for subpasta in ("subpasta", "subpasta/nivel2/nivel3"):
            with self.subTest(subpasta=subpasta):
                origem = self.pasta / subpasta / "origem.db"
                origem.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(origem)) as conn:
                    conn.executescript(DDL)
                    conn.commit()
                servico.validar_backup(backend="sqlite", caminho=origem)
                hash_origem = sha(origem)
                antes = {p.relative_to(self.pasta): sha(p) if p.is_file() else None
                         for p in self.pasta.rglob("*")}

                self.assert_erro("origem_na_pasta_de_backups", lambda: servico.criar_backup(
                    backend="sqlite", origem=origem, pasta=self.pasta, manter=1))

                depois = {p.relative_to(self.pasta): sha(p) if p.is_file() else None
                          for p in self.pasta.rglob("*")}
                self.assertEqual(depois, antes)
                self.assertEqual(sha(origem), hash_origem)
                self.assert_sem_staging()

    def test_hardlink_de_origem_recusado(self):
        alias = self.raiz / "alias.db"
        os.link(self.origem, alias)
        self.assert_erro("arquivo_invalido", self.criar)

    def test_links_simbolicos_recusados_quando_disponiveis(self):
        alias = self.raiz / "link"
        try:
            alias.symlink_to(self.pasta, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink indisponível: {type(exc).__name__}")
        self.assert_erro("link_ou_reparse_point", lambda: servico.criar_backup(
            backend="sqlite", origem=self.origem, pasta=alias))

    def test_duas_criacoes_mesmo_instante_nao_colidem(self):
        instante = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch.object(servico, "datetime", wraps=datetime) as relogio:
            relogio.now.return_value = instante
            a = self.criar(manter=None)
            b = self.criar(manter=None)
        self.assertNotEqual(a.caminho, b.caminho)
        self.assertNotEqual(a.identificador, b.identificador)
        self.assertEqual(len(self.arquivos()), 2)

    def test_colisao_real_na_publicacao_nao_sobrescreve(self):
        link_real = os.link
        colisao = []

        def publicar(origem, destino):
            # Concorrente cria o nome final no instante da publicação.
            destino.write_bytes(b"arquivo preexistente")
            colisao.append(destino)
            return link_real(origem, destino)

        with patch.object(servico.os, "link", side_effect=publicar):
            erro = self.assert_erro("operacao_falhou", self.criar)
        self.assertEqual(erro.fase, "publicacao")
        self.assertEqual(colisao[0].read_bytes(), b"arquivo preexistente")
        self.assert_sem_staging()

    def test_falhas_snapshot_validacao_publicacao_preservam_anteriores(self):
        anterior = self.criar(manter=None)
        hash_anterior = sha(anterior.caminho)
        falhas = [
            ("_abrir_leitura", sqlite3.OperationalError("falha snapshot")),
            ("_validar", servico.ErroBackup("validacao", "falha_injetada")),
            ("os.link", OSError("filesystem sem hardlink")),
        ]
        for alvo, erro in falhas:
            with self.subTest(fase=alvo):
                with patch("src.core.backup_sqlite." + alvo, side_effect=erro):
                    with self.assertRaises(servico.ErroBackup):
                        self.criar(manter=1)
                self.assertEqual(sha(anterior.caminho), hash_anterior)
                self.assertEqual(self.arquivos(), [anterior.caminho])
                self.assert_sem_staging()

    def test_falha_apos_algumas_paginas_limpa_snapshot_parcial(self):
        self.conn.execute("CREATE TABLE volume(bloco)")
        self.conn.executemany("INSERT INTO volume VALUES(?)", [(b"x" * 4096,)] * 20)
        self.conn.commit()
        chamadas = []

        def falhar(restantes, total):
            chamadas.append((restantes, total))
            raise OSError("falha controlada após passo de snapshot")

        self.assert_erro("operacao_falhou", lambda: self.criar(paginas=1, progresso=falhar))
        self.assertGreater(chamadas[0][0], 0)
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_cancelamento_antes_e_durante_snapshot(self):
        self.assert_erro("cancelado", lambda: self.criar(cancelar=lambda: True))
        cancelado = threading.Event()
        self.assert_erro("cancelado", lambda: self.criar(
            paginas=1, cancelar=cancelado.is_set,
            progresso=lambda restantes, total: cancelado.set()))
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_banco_bloqueado_respeita_prazo_cooperativo(self):
        self.conn.execute("BEGIN EXCLUSIVE")
        inicio = time.monotonic()
        try:
            self.assert_erro("prazo_excedido", lambda: self.criar(prazo=0.2))
        finally:
            self.conn.rollback()
        self.assertLess(time.monotonic() - inicio, 3)
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_falha_fsync_antes_publicacao_nao_publica(self):
        with patch.object(servico.os, "fsync", side_effect=OSError("fsync falhou")):
            self.assert_erro("operacao_falhou", self.criar)
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_sem_espaco_ao_criar_staging_preserva_anterior(self):
        anterior = self.criar(manter=None)
        hash_anterior = sha(anterior.caminho)
        abrir_real = os.open

        def falhar(caminho, *args, **kwargs):
            if Path(caminho).name == "snapshot.partial":
                raise OSError(errno.ENOSPC, "sem espaco sintetico")
            return abrir_real(caminho, *args, **kwargs)

        with patch.object(servico.os, "open", side_effect=falhar):
            erro = self.assert_erro("operacao_falhou", self.criar)
        self.assertEqual(erro.erro_sistema, errno.ENOSPC)
        self.assertEqual(sha(anterior.caminho), hash_anterior)
        self.assertEqual(self.arquivos(), [anterior.caminho])
        self.assert_sem_staging()

    def test_lock_existente_recusa_sem_remover_lock_alheio(self):
        lock = self.pasta / ".seagbh-backup.lock"
        lock.write_bytes(b"existente")
        self.assert_erro("pasta_ocupada", self.criar)
        self.assertEqual(lock.read_bytes(), b"existente")

    def test_lock_reentrante_impede_retencao_durante_criacao(self):
        tentativas = []

        def progresso(restantes, total):
            if not tentativas:
                erro = self.assert_erro("pasta_ocupada", lambda: servico.aplicar_retencao(
                    backend="sqlite", pasta=self.pasta))
                tentativas.append(erro.codigo)

        resultado = self.criar(progresso=progresso)
        self.assertEqual(tentativas, ["pasta_ocupada"])
        self.assertTrue(resultado.caminho.exists())

    def test_reparse_point_recusado_mesmo_sem_privilegio_para_criar_link(self):
        lstat_real = Path.lstat

        class Reparse:
            st_mode = stat.S_IFDIR
            st_file_attributes = 0x400

        def simular(caminho, *args, **kwargs):
            return Reparse() if caminho == self.pasta else lstat_real(caminho, *args, **kwargs)

        with patch.object(Path, "lstat", simular):
            self.assert_erro("link_ou_reparse_point", self.criar)

    def test_argumentos_invalidos_recusados_sem_criar_arquivos(self):
        for kwargs in ({"paginas": 0}, {"manter": False}, {"prazo": float("inf")},
                       {"prazo": 0}, {"cancelar": 1}, {"progresso": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(servico.ErroBackup):
                self.criar(**kwargs)
        self.assertEqual(list(self.pasta.iterdir()), [])


    def _gerenciado_semantico(self, indice, *, dados="", ddl=None):
        origem = self._artefato_semantico("origem-sem-" + str(indice), ddl=ddl, dados=dados)
        nome = f"seagbh-sqlite-v1-20260101T0000{indice:02d}000000Z-{indice:032x}.db"
        destino = self.pasta / nome
        origem.rename(destino)
        return destino

    def _reter_semantica(self, manter=1):
        return servico.aplicar_retencao(backend="sqlite", pasta=self.pasta,
                                        manter=manter, retencao_semantica=True)

    def test_retencao_semantica_separa_excedentes_e_preserva_resgates(self):
        bons = [self._gerenciado_semantico(i) for i in (1, 3, 5)]
        legados = (DDL.split("CREATE TABLE futuro")[0]
                   .replace("local_evento TEXT,", "local_evento TEXT NOT NULL,")
                   .replace("REFERENCES eventos(id),", "REFERENCES eventos(id) ON DELETE CASCADE,")
                   .replace("equipamento_id INTEGER NOT NULL REFERENCES equipamentos(id),\n data_movimentacao",
                            "equipamento_id INTEGER NOT NULL REFERENCES equipamentos(id) ON DELETE CASCADE,\n data_movimentacao"))
        preservados = [
            self._gerenciado_semantico(2, dados="PRAGMA user_version=99;"),
            self._gerenciado_semantico(4, dados="INSERT INTO movimentacoes VALUES(1,1,1,'D','retorno');"),
            self._gerenciado_semantico(6, dados="CREATE TABLE extra(id INTEGER);"),
            self._gerenciado_semantico(7, dados="INSERT INTO movimentacoes VALUES(1,1,1,'D',NULL);"),
            self._gerenciado_semantico(8, ddl=legados, dados="ALTER TABLE eventos DROP COLUMN notas;"),
            self._gerenciado_semantico(9, ddl=DDL.split("CREATE TABLE futuro")[0]),
        ]
        resgate = self.pasta / "resgate.db"
        resgate.write_bytes(b"resgate fora do catalogo")
        invalido = self.pasta / ("seagbh-sqlite-v1-20260101T000010000000Z-" + "0" * 32 + ".db")
        invalido.write_bytes(b"invalido")
        antes = {p: sha(p) for p in [*preservados, resgate, invalido, *bons]}
        resultado = self._reter_semantica(manter=2)
        self.assertTrue(resultado.semantica)
        self.assertEqual(resultado.removidos, (bons[0],))
        self.assertEqual(resultado.validos_preservados, 2)
        self.assertEqual(resultado.preservados_semantica, len(preservados))
        self.assertGreaterEqual(resultado.ignorados, len(preservados) + 2)
        self.assertIn("candidato_semantico_nao_elegivel_preservado", resultado.avisos)
        self.assertIn("candidato_nao_validado_preservado", resultado.avisos)
        for p in [*preservados, resgate, invalido, *bons[1:]]:
            self.assertEqual(sha(p), antes[p])
        self.assertFalse(bons[0].exists())
        self.assert_sem_staging()

    def test_retencao_semantica_sem_elegiveis_e_com_ultimo_elegivel(self):
        ruins = [self._gerenciado_semantico(i, dados="PRAGMA user_version=99;") for i in (1, 2)]
        resultado = self._reter_semantica()
        self.assertEqual(resultado.removidos, ())
        self.assertEqual(resultado.validos_preservados, 0)
        self.assertEqual(resultado.preservados_semantica, 2)
        unico = self._gerenciado_semantico(3)
        antes = {p: sha(p) for p in [*ruins, unico]}
        resultado = self._reter_semantica()
        self.assertEqual(resultado.removidos, ())
        self.assertEqual(resultado.validos_preservados, 1)
        self.assertEqual({p: sha(p) for p in antes}, antes)

    def test_retencao_semantica_publicacao_preserva_novo_nao_elegivel(self):
        anterior = self._gerenciado_semantico(1)
        antes = sha(anterior)
        novo = self.criar(manter=1, retencao_semantica=True)
        self.assertTrue(novo.caminho.is_file())
        self.assertIsNone(novo.validacao.diagnostico_semantico)
        self.assertEqual(novo.retencao.removidos, ())
        self.assertEqual(novo.retencao.validos_preservados, 1)
        self.assertEqual(novo.retencao.preservados_semantica, 1)
        self.assertEqual(sha(anterior), antes)
        self.assert_sem_staging()

    def test_retencao_semantica_protege_novo_elegivel_em_empate(self):
        origem = self._artefato_semantico("nova-origem")
        instante = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch.object(servico, "datetime", wraps=datetime) as relogio, \
                patch.object(servico, "uuid4", side_effect=[UUID(int=3), UUID(int=2), UUID(int=1)]):
            relogio.now.return_value = instante
            args = dict(backend="sqlite", origem=origem, pasta=self.pasta)
            anteriores = [servico.criar_backup(**args, manter=None) for _ in range(2)]
            novo = servico.criar_backup(**args, manter=1, retencao_semantica=True)
        self.assertLess(novo.caminho.name, min(r.caminho.name for r in anteriores))
        self.assertEqual(set(novo.retencao.removidos), {r.caminho for r in anteriores})
        self.assertEqual(novo.retencao.validos_preservados, 1)
        self.assertEqual(sha(novo.caminho), novo.sha256)

    def test_retencao_semantica_falha_diagnostico_preserva_artefato(self):
        a, b, c = [self._gerenciado_semantico(i) for i in (1, 2, 3)]
        antes = sha(a)
        real = servico._validar
        def validar(caminho, controle, **kwargs):
            if caminho == a:
                self.assertTrue(kwargs["diagnosticar_semantica"])
                raise servico.ErroBackup("validacao", "diagnostico_semantico_falhou")
            return real(caminho, controle, **kwargs)
        with patch.object(servico, "_validar", side_effect=validar):
            resultado = self._reter_semantica()
        self.assertEqual(resultado.removidos, (b,))
        self.assertEqual(resultado.validos_preservados, 1)
        self.assertEqual(sha(a), antes)
        self.assertTrue(c.exists())
        self.assertIn("candidato_nao_validado_preservado", resultado.avisos)

    def test_retencao_semantica_revalidacao_impede_exclusao(self):
        for indice, modo in enumerate(("hash", "diagnostico", "ausente"), start=1):
            with self.subTest(modo=modo):
                a, b = [self._gerenciado_semantico(i) for i in (indice * 10, indice * 10 + 1)]
                antes = sha(a)
                chamadas = 0
                real = servico._validar
                def validar(caminho, controle, **kwargs):
                    nonlocal chamadas
                    atual = real(caminho, controle, **kwargs)
                    if caminho == a:
                        chamadas += 1
                        if chamadas == 2:
                            if modo == "hash":
                                with closing(sqlite3.connect(a)) as conn:
                                    conn.execute("UPDATE equipamentos SET nome='Alterado'")
                                    conn.commit()
                                return real(caminho, controle, **kwargs)
                            if modo == "diagnostico":
                                diag = servico.replace(atual.diagnostico_semantico,
                                                       achados_negocio=("ocupacao_simultanea",))
                                return servico.replace(atual, diagnostico_semantico=diag)
                            return servico.replace(atual, diagnostico_semantico=None)
                    return atual
                with patch.object(servico, "_validar", side_effect=validar):
                    resultado = self._reter_semantica()
                self.assertEqual(chamadas, 2)
                self.assertEqual(resultado.removidos, ())
                codigo = ("candidato_alterado" if modo == "hash"
                          else "candidato_semantico_nao_reconfirmado")
                self.assertIn("retencao_incompleta:" + codigo, resultado.avisos)
                self.assertTrue(a.exists())
                self.assertTrue(b.exists())
                if modo != "hash":
                    self.assertEqual(sha(a), antes)
                else:
                    self.assertNotEqual(sha(a), antes)
                a.unlink()
                b.unlink()

    def test_retencao_semantica_prazo_na_triagem_nao_exclui(self):
        arquivos = [self._gerenciado_semantico(i) for i in (1, 2, 3)]
        antes = {p: sha(p) for p in arquivos}
        real = servico._validar
        def validar(caminho, controle, **kwargs):
            if caminho == arquivos[-1]:
                raise servico.ErroBackup("validacao", "prazo_excedido")
            return real(caminho, controle, **kwargs)
        with patch.object(servico, "_validar", side_effect=validar):
            resultado = self._reter_semantica()
        self.assertEqual(resultado.removidos, ())
        self.assertIn("retencao_incompleta:prazo_excedido", resultado.avisos)
        self.assertEqual({p: sha(p) for p in arquivos}, antes)
        self.assert_sem_staging()

    def test_retencao_semantica_cancelamento_pos_publicacao_preserva(self):
        anterior = self._gerenciado_semantico(1)
        antes = sha(anterior)
        publicado = threading.Event()
        sincronizar = servico._sincronizar_pasta
        def concluir(pasta):
            sincronizar(pasta)
            publicado.set()
        with patch.object(servico, "_sincronizar_pasta", side_effect=concluir):
            novo = self.criar(manter=1, retencao_semantica=True, cancelar=publicado.is_set)
        self.assertTrue(novo.caminho.exists())
        self.assertEqual(novo.retencao.removidos, ())
        self.assertIn("retencao_incompleta:cancelado", novo.retencao.avisos)
        self.assertEqual(sha(anterior), antes)

    def test_retencao_semantica_argumento_invalido_e_modo_desabilitado(self):
        with patch.object(servico, "_caminho") as caminho:
            for valor in (1, None, "true"):
                with self.subTest(valor=valor):
                    self.assert_erro("modo_retencao_semantica_invalido",
                                     lambda: self.criar(retencao_semantica=valor))
                    self.assert_erro("modo_retencao_semantica_invalido",
                                     lambda: servico.aplicar_retencao(backend="sqlite",
                                         pasta=self.pasta, retencao_semantica=valor))
            caminho.assert_not_called()
        with patch.object(servico, "_retencao") as reter:
            novo = self.criar(manter=None, retencao_semantica=True)
        reter.assert_not_called()
        self.assertIsNone(novo.retencao)
        self.assertTrue(novo.caminho.exists())

    def test_retencao_padrao_dez_ordena_por_criacao_nao_mtime(self):
        inicio = datetime(2026, 1, 1, tzinfo=timezone.utc)
        instantes = [inicio + timedelta(seconds=i) for i in range(12)]
        # wraps preserva strptime, usado para validar nomes durante a retenção.
        with patch.object(servico, "datetime", wraps=datetime) as relogio:
            relogio.now.side_effect = instantes
            criados = [self.criar(manter=None) for _ in range(11)]
            for indice, resultado in enumerate(criados):
                os.utime(resultado.caminho, (1000 - indice, 1000 - indice))
            novo = self.criar()
        self.assertEqual([r.criado_em for r in [*criados, novo]], instantes)
        self.assertEqual(len(self.arquivos()), 10)
        self.assertFalse(criados[0].caminho.exists())
        self.assertFalse(criados[1].caminho.exists())
        self.assertTrue(novo.caminho.exists())
        self.assertEqual(len(novo.retencao.removidos), 2)
        self.assertEqual(novo.retencao.validos_preservados, 10)
        self.assertFalse(novo.retencao.semantica)
        self.assertEqual(novo.retencao.preservados_semantica, 0)

    def test_retencao_com_timestamps_iguais_desempata_por_nome_e_protege_novo(self):
        instante = datetime(2026, 1, 1, tzinfo=timezone.utc)
        # Ordem de UUID inversa à criação; o novo seria o primeiro por nome.
        with patch.object(servico, "datetime", wraps=datetime) as relogio, \
                patch.object(servico, "uuid4", side_effect=[UUID(int=i) for i in range(11, -1, -1)]):
            relogio.now.return_value = instante
            criados = [self.criar(manter=None) for _ in range(11)]
            novo = self.criar()
        self.assertEqual({r.criado_em for r in [*criados, novo]}, {instante})
        self.assertLess(novo.caminho.name, min(r.caminho.name for r in criados))
        esperados = tuple(sorted((r.caminho for r in criados), key=lambda p: p.name)[:2])
        self.assertEqual(novo.retencao.removidos, esperados)
        self.assertEqual(len(novo.retencao.removidos), 2)
        self.assertTrue(novo.caminho.exists())
        self.assertNotIn(novo.caminho, novo.retencao.removidos)
        self.assertEqual(len(self.arquivos()), 10)
        self.assertEqual(novo.retencao.validos_preservados, 10)
        self.assertEqual(novo.retencao.avisos, ())
        for caminho in self.arquivos():
            self.assertTrue(servico.validar_backup(backend="sqlite", caminho=caminho).integridade_fisica)

    def test_retencao_preserva_legado_parcial_resgate_e_gerenciado_invalido(self):
        for nome in ("seaghb_backup_2026-01-01.db", "resgate.db", "snapshot.partial",
                     "seagbh-sqlite-v1-20260101T000000000000Z-" + "0" * 32 + ".db"):
            (self.pasta / nome).write_bytes(b"nao gerenciado ou invalido")
        anteriores = {p: p.read_bytes() for p in self.pasta.iterdir()}
        a = self.criar(manter=None)
        b = self.criar(manter=1)
        self.assertFalse(a.caminho.exists())
        self.assertTrue(b.caminho.exists())
        for caminho, conteudo in anteriores.items():
            self.assertEqual(caminho.read_bytes(), conteudo)
        self.assertIn("candidato_nao_validado_preservado", b.retencao.avisos)

    def test_retencao_nunca_remove_ultima_valida(self):
        unico = self.criar()
        resultado = servico.aplicar_retencao(backend="sqlite", pasta=self.pasta, manter=1)
        self.assertEqual(resultado.removidos, ())
        self.assertTrue(unico.caminho.exists())
        self.assert_erro("retencao_invalida", lambda: self.criar(manter=0))

    def test_falha_exclusao_retorna_backup_criado_com_aviso(self):
        anterior = self.criar(manter=None)
        hash_anterior = sha(anterior.caminho)
        unlink_real = Path.unlink

        def falhar(caminho, *args, **kwargs):
            if caminho == anterior.caminho:
                raise PermissionError("exclusão negada")
            return unlink_real(caminho, *args, **kwargs)

        with patch.object(Path, "unlink", falhar):
            novo = self.criar(manter=1)
        self.assertTrue(novo.caminho.exists())
        self.assertEqual(sha(anterior.caminho), hash_anterior)
        self.assertIn("retencao_incompleta:erro_io", novo.retencao.avisos)
        self.assertEqual(len(self.arquivos()), 2)

    def test_retencao_publica_remove_somente_excedentes_validos(self):
        inicio = datetime(2026, 1, 1, tzinfo=timezone.utc)
        instantes = [inicio + timedelta(seconds=i) for i in range(3)]
        with patch.object(servico, "datetime", wraps=datetime) as relogio:
            relogio.now.side_effect = instantes
            criados = [self.criar(manter=None) for _ in range(3)]
        self.assertEqual([r.criado_em for r in criados], instantes)
        resultado = servico.aplicar_retencao(backend="sqlite", pasta=self.pasta, manter=1)
        self.assertEqual(set(resultado.removidos), {r.caminho for r in criados[:2]})
        self.assertEqual(self.arquivos(), [criados[-1].caminho])
        self.assertEqual(resultado.validos_preservados, 1)
        self.assertEqual(resultado.avisos, ())

    def test_retencao_preserva_arquivo_com_outro_hardlink(self):
        anterior = self.criar(manter=None)
        alias = self.raiz / "preservado.db"
        os.link(anterior.caminho, alias)
        novo = self.criar(manter=1)
        self.assertTrue(anterior.caminho.exists())
        self.assertEqual(sha(alias), anterior.sha256)
        self.assertTrue(novo.caminho.exists())
        self.assertIn("candidato_nao_validado_preservado", novo.retencao.avisos)

    def test_erro_inesperado_de_retencao_nao_oculta_publicacao(self):
        anterior = self.criar(manter=None)
        with patch.object(servico, "_retencao", side_effect=RuntimeError("falha sintetica")):
            novo = self.criar()
        self.assertTrue(novo.caminho.exists())
        self.assertEqual(sha(anterior.caminho), anterior.sha256)
        self.assertIn("pos_publicacao_incompleta:RuntimeError", novo.avisos)

    def test_cancelamento_apos_publicacao_vira_aviso_de_retencao(self):
        publicado = threading.Event()
        sincronizar = servico._sincronizar_pasta

        def concluir(pasta):
            publicado.set()
            sincronizar(pasta)

        with patch.object(servico, "_sincronizar_pasta", side_effect=concluir):
            resultado = self.criar(cancelar=publicado.is_set)
        self.assertTrue(resultado.caminho.exists())
        self.assertIn("retencao_incompleta:cancelado", resultado.retencao.avisos)

    def test_falha_limpeza_staging_apos_publicacao_e_visivel(self):
        unlink_real = Path.unlink

        def falhar(caminho, *args, **kwargs):
            if caminho.name == "snapshot.partial":
                raise PermissionError("limpeza negada")
            return unlink_real(caminho, *args, **kwargs)

        with patch.object(Path, "unlink", falhar):
            resultado = self.criar()
        self.assertTrue(resultado.caminho.exists())
        self.assertIn("limpeza_staging_falhou", resultado.avisos)
        self.assertIn("retencao_nao_executada", resultado.avisos)
        self.assertIsNone(resultado.retencao)

    def test_falha_limpeza_antes_publicacao_preserva_erro_e_avisa(self):
        unlink_real = Path.unlink

        def falhar(caminho, *args, **kwargs):
            if caminho.name == "snapshot.partial":
                raise PermissionError("limpeza negada")
            return unlink_real(caminho, *args, **kwargs)

        with patch.object(Path, "unlink", falhar), patch.object(
                servico, "_validar", side_effect=servico.ErroBackup("validacao", "falha_injetada")):
            erro = self.assert_erro("falha_injetada", self.criar)
        self.assertIn("limpeza_staging_falhou", erro.avisos)
        self.assertEqual(self.arquivos(), [])

    def test_falha_sincronizacao_apos_publicacao_nao_finge_criacao_falha(self):
        with patch.object(servico, "_sincronizar_pasta", side_effect=OSError("io")):
            resultado = self.criar()
        self.assertEqual(resultado.sha256, sha(resultado.caminho))
        self.assertIn("sincronizacao_diretorio_nao_confirmada", resultado.avisos)
        self.assertIn("retencao_nao_executada", resultado.avisos)

    def test_diagnostico_nao_expoe_texto_bruto_de_excecao(self):
        with patch.object(servico, "_abrir_leitura", side_effect=OSError("conteudo privado sintetico")):
            erro = self.assert_erro("operacao_falhou", self.criar)
        self.assertNotIn("conteudo privado", str(erro))
        self.assertEqual(erro.causa, "OSError")
        self.assertEqual(erro.fase, "snapshot")

    def test_backend_postgres_recusado_antes_de_sql_ou_io(self):
        with patch.object(servico, "_caminho") as caminho, patch.object(sqlite3, "connect") as conectar:
            chamadas = (
                lambda: servico.criar_backup(backend="postgres", origem=self.origem, pasta=self.pasta),
                lambda: servico.validar_backup(backend="postgres", caminho=self.origem),
                lambda: servico.aplicar_retencao(backend="postgres", pasta=self.pasta),
            )
            for chamada in chamadas:
                self.assert_erro("backend_nao_suportado", chamada)
            caminho.assert_not_called()
            conectar.assert_not_called()

    def test_origem_aberta_exclusivamente_mode_ro_e_conexoes_fechadas(self):
        conectar_real = sqlite3.connect
        conexoes = []
        aberturas = []

        def conectar(caminho, *args, **kwargs):
            conn = conectar_real(caminho, *args, **kwargs)
            conexoes.append(conn)
            aberturas.append((str(caminho), kwargs))
            return conn

        with patch.object(servico.sqlite3, "connect", side_effect=conectar):
            resultado = self.criar()
        fontes = [(uri, args) for uri, args in aberturas if uri.startswith(self.origem.as_uri())]
        self.assertTrue(fontes)
        self.assertTrue(all(uri.endswith("?mode=ro") and args["uri"] for uri, args in fontes))
        for conn in conexoes:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        self.assertTrue(resultado.caminho.exists())

    def test_conexoes_fechadas_apos_falha_no_meio_do_snapshot(self):
        conectar_real = sqlite3.connect
        conexoes = []

        def conectar(*args, **kwargs):
            conn = conectar_real(*args, **kwargs)
            conexoes.append(conn)
            return conn

        def falhar(restantes, total):
            raise RuntimeError("falha sintetica")

        with patch.object(servico.sqlite3, "connect", side_effect=conectar):
            self.assert_erro("operacao_falhou", lambda: self.criar(progresso=falhar))
        self.assertEqual(len(conexoes), 2)
        for conn in conexoes:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_modulo_isolado_sem_importar_ui_database_ou_rede(self):
        programa = """
import importlib.abc, sys
class Bloquear(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'PyQt6','psycopg','firebase_admin','requests','socket'} or fullname in {'src.core.database','core.database'}:
            raise RuntimeError('import proibido: ' + fullname)
sys.meta_path.insert(0, Bloquear())
import src.core.backup_sqlite
resultado = src.core.backup_sqlite.criar_backup(backend='sqlite', origem=sys.argv[1], pasta=sys.argv[2])
src.core.backup_sqlite.validar_backup(backend='sqlite', caminho=resultado.caminho)
src.core.backup_sqlite.validar_backup(backend='sqlite', caminho=resultado.caminho, diagnosticar_semantica=True)
src.core.backup_sqlite.aplicar_retencao(backend='sqlite', pasta=sys.argv[2])
"""
        resultado = subprocess.run([sys.executable, "-B", "-c", programa,
                                    str(self.origem), str(self.pasta)],
                                   capture_output=True, text=True, timeout=5)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)


if __name__ == "__main__":
    unittest.main()
