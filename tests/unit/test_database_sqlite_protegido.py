"""Integração explícita de Database com SQLite temporário e barreira real."""

from argparse import Namespace
from contextlib import closing, redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

from src.core import conexao_sqlite_protegida as protegido
from src.core import database
from src.core.barreira_sqlite import adquirir_manutencao


_SONDA = """
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

from src.core.barreira_sqlite import ErroBarreira, adquirir_manutencao
from src.core.database import Database

banco = Path(sys.argv[1])
acao = sys.argv[2]
try:
    if acao == "manutencao":
        with adquirir_manutencao(backend="sqlite", banco=banco, prazo=0):
            resultado = "livre"
    elif acao == "abrir":
        with patch.object(sqlite3, "connect", side_effect=AssertionError("connect antes do lock")):
            db = Database(banco_sqlite_protegido=banco)
            db.fechar()
        resultado = "aberto"
    else:
        with closing(sqlite3.connect(banco, timeout=0)) as conexao:
            with closing(conexao.execute("PRAGMA wal_checkpoint(TRUNCATE)")) as cursor:
                resultado = cursor.fetchone()
except ErroBarreira as erro:
    resultado = erro.codigo
print(json.dumps(resultado))
"""


class DatabaseSQLiteProtegidoTests(unittest.TestCase):
    def setUp(self):
        temporario = tempfile.TemporaryDirectory(prefix="seagbh-database-protegido-")
        self.addCleanup(temporario.cleanup)
        self.addCleanup(self.assertEqual, protegido._SESSOES_ABERTAS,
                        protegido._SESSOES_ABERTAS.copy())
        self.banco = Path(temporario.name).resolve() / "sintetico.db"
        self.conectar = sqlite3.connect

    def abrir(self):
        db = database.Database(banco_sqlite_protegido=self.banco)
        self.addCleanup(db.fechar)
        return db


    def test_configuracao_sessao_sqlite_fixa_caminho_e_backend(self):
        outro = self.banco.with_name("outro.db")
        with patch.object(database, "_load_env_file") as carregar, \
             patch.object(database, "get_db_path", return_value=str(self.banco)) as caminho, \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "sqlite"}, clear=True):
            principal = database.Database()
            self.addCleanup(principal.fechar)
            config = principal.configuracao_sessao
            principal.cadastrar_equipamento("FIXO", "Mesa", "", "")
            os.environ["SEAGBH_DB_ENGINE"] = "postgres"
            caminho.return_value = str(outro)
            with patch.object(database, "psycopg") as driver:
                worker = database.Database(_configuracao=config)
                try:
                    self.assertEqual(worker.backend, "sqlite")
                    self.assertIs(worker.configuracao_sessao, config)
                    self.assertIsNot(worker.conn, principal.conn)
                    self.assertEqual(worker.cursor.execute(
                        "SELECT codigo_barras FROM equipamentos").fetchall(), [("FIXO",)])
                finally:
                    worker.fechar()
                driver.connect.assert_not_called()
            carregar.assert_called_once()
            caminho.assert_called_once()
        self.assertFalse(outro.exists())
        self.assertFalse(config.protegido)
        with self.assertRaises(AttributeError):
            config.caminho = str(outro)

    def test_configuracao_protegida_preserva_modo_sem_fallback(self):
        principal = self.abrir()
        config = principal.configuracao_sessao
        self.assertTrue(config.protegido)
        self.assertEqual(config.caminho, str(self.banco))
        principal.fechar()
        with adquirir_manutencao(backend="sqlite", banco=self.banco), \
             patch.object(database, "_load_env_file") as carregar, \
             patch.object(database, "get_db_path") as caminho, \
             patch.object(sqlite3, "connect") as conectar:
            from src.core.barreira_sqlite import ErroBarreira
            with self.assertRaises(ErroBarreira):
                database.Database(_configuracao=config)
            carregar.assert_not_called()
            caminho.assert_not_called()
            conectar.assert_not_called()
        worker = database.Database(_configuracao=config)
        try:
            self.assertEqual(worker.configuracao_sessao, config)
            self.assertEqual(worker.banco_backup_protegido, self.banco)
        finally:
            worker.fechar()

    def test_configuracao_postgres_fixa_parametros_sem_representar_senha(self):
        driver = Mock()
        driver.connect.side_effect = [Mock(), Mock()]
        with patch.object(database, "psycopg", driver), \
             patch.object(database, "_load_env_file") as carregar, \
             patch.object(database.Database, "_criar_tabelas"), \
             patch.object(database.Database, "_atualizar_estrutura"), \
             patch.object(sqlite3, "connect") as conectar, \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "postgresql",
                 "SEAGBH_DB_HOST": "sintetico.invalid", "SEAGBH_DB_PORT": "5433",
                 "SEAGBH_DB_NAME": "sintetico", "SEAGBH_DB_USER": "usuario",
                 "SEAGBH_DB_PASSWORD": "senha-sintetica-nao-real",
                 "SEAGBH_DB_TIMEOUT": "7"}, clear=True):
            principal = database.Database()
            self.addCleanup(principal.fechar)
            config = principal.configuracao_sessao
            os.environ.clear()
            os.environ.update({"SEAGBH_DB_ENGINE": "sqlite", "SEAGBH_DB_HOST": "outro.invalid"})
            worker = database.Database(_configuracao=config)
            try:
                self.assertEqual(worker.backend, "postgres")
                self.assertIsNot(worker.conn, principal.conn)
                self.assertEqual(driver.connect.call_args_list[0], driver.connect.call_args_list[1])
                self.assertNotIn("senha-sintetica-nao-real", repr(config))
                self.assertNotIn("sintetico.invalid", str(config))
            finally:
                worker.fechar()
            carregar.assert_called_once()
            conectar.assert_not_called()

    def test_configuracao_invalida_ou_ambigua_recusada_antes_de_io(self):
        with patch.object(database, "_load_env_file") as carregar, \
             patch.object(sqlite3, "connect") as conectar:
            for kwargs in ({"_configuracao": object()},
                           {"_configuracao": database._ConfiguracaoSessao("sqlite", str(self.banco)),
                            "banco_sqlite_protegido": self.banco}):
                with self.subTest(kwargs=tuple(kwargs)), self.assertRaises(ValueError):
                    database.Database(**kwargs)
            carregar.assert_not_called()
            conectar.assert_not_called()


    def test_piloto_existente_recusa_ausencia_sem_criar_e_libera_concessao(self):
        antes = protegido._SESSOES_ABERTAS.copy()
        with patch.object(database, "_load_env_file") as carregar, \
             patch.object(database, "get_db_path") as caminho, \
             patch.object(database.Database, "_criar_tabelas") as ddl:
            with self.assertRaises(sqlite3.OperationalError):
                database.Database(banco_sqlite_protegido=self.banco,
                                  sqlite_somente_existente=True)
            carregar.assert_not_called()
            caminho.assert_not_called()
            ddl.assert_not_called()
        self.assertFalse(self.banco.exists())
        self.assertEqual(protegido._SESSOES_ABERTAS, antes)
        self.assertEqual(self.sondar(), "livre")

    def test_piloto_existente_modo_rw_escapa_uri_e_propaga_a_fabrica(self):
        self.banco = self.banco.with_name("sintetico #%.db")
        principal = self.abrir()
        principal.cadastrar_equipamento("FIXO", "Mesa", "", "")
        principal.fechar()
        real = self.conectar
        def verificar(alvo_uri, **kwargs):
            self.assertEqual(alvo_uri, self.banco.as_uri() + "?mode=rw")
            self.assertTrue(kwargs["uri"])
            return real(alvo_uri, **kwargs)
        with patch.object(sqlite3, "connect", side_effect=verificar) as conectar:
            db = database.Database(banco_sqlite_protegido=self.banco,
                                   sqlite_somente_existente=True)
            try:
                config = db.configuracao_sessao
                self.assertTrue(config.somente_existente)
                worker = database.Database(_configuracao=config)
                try:
                    worker.cursor.execute("SELECT codigo_barras FROM equipamentos")
                    self.assertEqual(worker.cursor.fetchall(), [("FIXO",)])
                finally:
                    worker.fechar()
            finally:
                db.fechar()
            self.assertEqual(conectar.call_count, 2)
        self.assertEqual(self.sondar(), "livre")
        self.banco.unlink()
        with self.assertRaises(sqlite3.OperationalError):
            database.Database(_configuracao=config)
        self.assertFalse(self.banco.exists())
        self.assertEqual(self.sondar(), "livre")

    def test_piloto_existente_recusa_manutencao_sem_fallback(self):
        with adquirir_manutencao(backend="sqlite", banco=self.banco), \
             patch.object(sqlite3, "connect") as conectar:
            from src.core.barreira_sqlite import ErroBarreira
            with self.assertRaises(ErroBarreira):
                database.Database(banco_sqlite_protegido=self.banco,
                                  sqlite_somente_existente=True)
            conectar.assert_not_called()
        self.assertFalse(self.banco.exists())

    def test_modo_existente_invalido_recusado_antes_de_io(self):
        with patch.object(database, "_load_env_file") as carregar, \
             patch.object(protegido, "adquirir_uso_operacional") as reservar, \
             patch.object(sqlite3, "connect") as conectar:
            for kwargs in ({"sqlite_somente_existente": True},
                           {"banco_sqlite_protegido": self.banco, "sqlite_somente_existente": 1}):
                with self.subTest(kwargs=tuple(kwargs)), self.assertRaises(ValueError):
                    database.Database(**kwargs)
            with self.assertRaises(ValueError):
                protegido.abrir_conexao_operacional(banco=self.banco, somente_existente=1)
            carregar.assert_not_called()
            reservar.assert_not_called()
            conectar.assert_not_called()

    def test_consulta_protegida_snapshot_e_sem_bootstrap(self):
        self.banco = self.banco.with_name("consulta #%.db")
        principal = self.abrir()
        principal.cadastrar_equipamento("A", "Mesa", "", "")
        principal.fechar()
        principal = database.Database(banco_sqlite_protegido=self.banco,
                                      sqlite_somente_existente=True)
        self.addCleanup(principal.fechar)
        config = principal.configuracao_sessao
        with patch.object(database.Database, "_criar_tabelas") as ddl, \
             patch.object(database.Database, "_atualizar_estrutura") as migrar, \
             patch.object(sqlite3, "connect", wraps=self.conectar) as conectar:
            consulta = database.Database(_configuracao=config, _consulta_protegida=True)
            try:
                self.assertEqual(conectar.call_args.args[0], self.banco.as_uri() + "?mode=ro")
                self.assertTrue(conectar.call_args.kwargs["uri"])
                self.assertEqual(len(consulta.todos_equipamentos_completos()), 1)
                principal.cadastrar_equipamento("B", "Cadeira", "", "")
                self.assertEqual(len(consulta.todos_equipamentos_completos()), 1)
                self.assertEqual(self.sondar(), "ocupado")
            finally:
                consulta.fechar()
            consulta = database.Database(_configuracao=config, _consulta_protegida=True)
            try:
                self.assertEqual(len(consulta.todos_equipamentos_completos()), 2)
            finally:
                consulta.fechar()
            ddl.assert_not_called()
            migrar.assert_not_called()
        principal.fechar()
        self.assertEqual(self.sondar(), "livre")

    def test_consulta_protegida_recusa_escritas_e_nao_reinicia_snapshot(self):
        principal = self.abrir()
        principal.fechar()
        config = database._ConfiguracaoSessao("sqlite", str(self.banco), True,
                                               somente_existente=True)
        for sql in ("DELETE FROM equipamentos", "CREATE TEMP TABLE proibida (id)",
                    "CREATE TABLE proibida (id)", "PRAGMA query_only = OFF",
                    "ATTACH DATABASE ':memory:' AS extra", "COMMIT"):
            with self.subTest(sql=sql):
                consulta = database.Database(_configuracao=config, _consulta_protegida=True)
                try:
                    with self.assertRaises(sqlite3.DatabaseError):
                        consulta.cursor.execute(sql)
                    with self.assertRaises(RuntimeError):
                        consulta.todos_equipamentos_completos()
                finally:
                    consulta.fechar()
        consulta = database.Database(_configuracao=config, _consulta_protegida=True)
        try:
            with self.assertRaises(RuntimeError):
                consulta.conn.commit()
        finally:
            consulta.fechar()
        self.assertEqual(self.sondar(), "livre")

    def test_consulta_protegida_ausente_ou_manutencao_sem_fallback(self):
        config = database._ConfiguracaoSessao("sqlite", str(self.banco), True,
                                               somente_existente=True)
        with patch.object(database.Database, "_criar_tabelas") as ddl:
            with self.assertRaises(sqlite3.OperationalError):
                database.Database(_configuracao=config, _consulta_protegida=True)
            ddl.assert_not_called()
        self.assertFalse(self.banco.exists())
        self.assertEqual(self.sondar(), "livre")
        from src.core.barreira_sqlite import ErroBarreira
        with adquirir_manutencao(backend="sqlite", banco=self.banco), \
             patch.object(sqlite3, "connect") as conectar:
            with self.assertRaises(ErroBarreira):
                database.Database(_configuracao=config, _consulta_protegida=True)
            conectar.assert_not_called()
        self.assertFalse(self.banco.exists())

    def test_consulta_protegida_invalida_antes_de_io(self):
        with patch.object(sqlite3, "connect") as conectar, \
             patch.object(database, "_load_env_file") as carregar:
            for config in (None, database._ConfiguracaoSessao("sqlite", str(self.banco)),
                           database._ConfiguracaoSessao("sqlite", str(self.banco), True),
                           database._ConfiguracaoSessao("postgres")):
                with self.subTest(config=config), self.assertRaises(ValueError):
                    database.Database(_configuracao=config, _consulta_protegida=True)
            with self.assertRaises(ValueError):
                protegido.abrir_conexao_operacional(banco=self.banco, somente_leitura=True,
                                                     somente_existente=True)
            conectar.assert_not_called()
            carregar.assert_not_called()

    def sondar(self, acao="manutencao"):
        resultado = subprocess.run(
            [sys.executable, "-B", "-W", "error::ResourceWarning", "-c",
             _SONDA, str(self.banco), acao],
            capture_output=True, text=True, timeout=15, check=True,
        )
        self.assertEqual(resultado.stderr, "")
        return json.loads(resultado.stdout)

    def injetar_conexao(self, tipo):
        def conectar(caminho, **opcoes):
            self.assertEqual(caminho, self.banco)
            self.assertTrue(opcoes.get("check_same_thread", True))
            return self.conectar(caminho, factory=tipo, **opcoes)
        return patch.object(protegido.sqlite3, "connect", side_effect=conectar)

    def query_externa(self, sql):
        with closing(self.conectar(self.banco)) as conexao:
            with closing(conexao.execute(sql)) as cursor:
                return cursor.fetchall()

    def criar_legado(self):
        with closing(self.conectar(self.banco)) as conexao:
            with closing(conexao.executescript("""
                CREATE TABLE eventos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nome_evento TEXT NOT NULL, responsavel TEXT NOT NULL,
                    data_inicio TEXT NOT NULL, data_fim TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Agendado'
                );
                INSERT INTO eventos VALUES (40, 'Legado', 'Equipe', '01/01/2000',
                                             '02/01/2000', 'Agendado');
            """)):
                pass

    def criar_evento(self, db, itens=()):
        return db.criar_evento("Evento", "Sala", "Equipe", "01/01/2000", "02/01/2000", itens)



    def _auditoria_atomica(self, fase):
        for rota in ("padrao", "protegido"):
            for operacao in ("cadastro", "edicao", "exclusao", "evento"):
                with self.subTest(rota=rota, operacao=operacao, fase=fase):
                    self.banco = self.banco.with_name(f"audit-{rota}-{operacao}-{fase}.db")
                    falha = (KeyboardInterrupt("auditoria sintética") if fase == "interrupcao"
                             else sqlite3.OperationalError("auditoria sintética"))
                    class Cursor(sqlite3.Cursor):
                        def execute(self, sql, params=()):
                            if self.connection.armada and "INSERT INTO auditoria" in sql:
                                if fase == "antes":
                                    raise falha
                                resultado = super().execute(sql, params)
                                if fase in ("depois", "interrupcao"):
                                    raise falha
                                return resultado
                            return super().execute(sql, params)
                    class Conexao(sqlite3.Connection):
                        armada = False
                        commits = 0
                        def cursor(self):
                            return super().cursor(factory=Cursor)
                        def commit(self):
                            if self.armada and fase == "commit":
                                raise falha
                            resultado = super().commit()
                            type(self).commits += 1
                            return resultado
                    fabrica = self.injetar_conexao_padrao if rota == "padrao" else self.injetar_conexao
                    abrir = self.abrir_padrao if rota == "padrao" else self.abrir
                    with fabrica(Conexao):
                        db = abrir()
                    self.assertIsNone(db.cadastrar_equipamento("BASE", "Original", "", "Sala"))
                    item = db.obter_id_por_codigo("BASE")
                    # Histórico real a preservar em uma exclusão que falhe.
                    if operacao == "exclusao":
                        evento = self.criar_evento(db, [item])
                        db.registrar_retorno(evento, "BASE")
                        db.cadastrar_saida_manutencao(item, "Oficina")
                        manut = self.query_externa("SELECT id FROM manutencao")[0][0]
                        db.registrar_retorno_manutencao(manut)
                    def estado():
                        return tuple(self.query_externa("SELECT * FROM " + tabela + " ORDER BY 1")
                                     for tabela in ("equipamentos", "eventos", "movimentacoes",
                                                    "manutencao", "auditoria", "sqlite_sequence"))
                    antes = estado()
                    self.assertEqual(antes[4], [])
                    acoes = {
                        "cadastro": lambda: db.cadastrar_equipamento("NOVO", "Novo", "", "", auditar=True),
                        "edicao": lambda: db.editar_equipamento(item, "Editado", "", "Outra", auditar=True),
                        "exclusao": lambda: db.remover_equipamento(item, auditar=True),
                        "evento": lambda: db.criar_evento("Novo", "Sala", "Equipe", "01/01/2000",
                                                         "02/01/2000", [item], auditar=True),
                    }
                    commits = Conexao.commits
                    if fase != "sucesso":
                        Conexao.armada = True
                        try:
                            with self.assertRaises(type(falha)) as capturada:
                                acoes[operacao]()
                            self.assertIs(capturada.exception, falha)
                        finally:
                            Conexao.armada = False
                        self.assertEqual(estado(), antes)
                        self.assertEqual(Conexao.commits, commits)
                    resultado = acoes[operacao]()
                    self.assertEqual(Conexao.commits, commits + 1)
                    tabela = "eventos" if operacao == "evento" else "equipamentos"
                    alvo = resultado if operacao in ("cadastro", "evento") else item
                    self.assertGreater(alvo, 0)
                    acao, detalhes = {
                        "cadastro": ("CADASTRO", "NOVO | Novo"),
                        "edicao": ("EDIÇÃO", "Nome: Editado | Local: Outra"),
                        "exclusao": ("EXCLUSÃO", ""),
                        "evento": ("CRIAÇÃO", "Novo | 1 equips"),
                    }[operacao]
                    self.assertEqual(self.query_externa("SELECT tabela,item_id,acao,detalhes FROM auditoria"),
                                     [(tabela, alvo, acao, detalhes)])
                    if operacao == "cadastro":
                        self.assertEqual(db.obter_id_por_codigo("NOVO"), alvo)
                    elif operacao == "edicao":
                        self.assertEqual(db.obter_nome_equipamento(item), "Editado")
                    elif operacao == "exclusao":
                        self.assertIsNone(db.obter_equipamento(item))
                        self.assertEqual(self.query_externa("SELECT id FROM movimentacoes"), [])
                        self.assertEqual(self.query_externa("SELECT id FROM manutencao"), [])
                    else:
                        self.assertEqual(self.query_externa("SELECT evento_id,equipamento_id,tipo FROM movimentacoes"),
                                         [(alvo, item, "saida")])
                    db.fechar()
                    reaberto = abrir()
                    self.assertEqual(self.query_externa("SELECT COUNT(*) FROM auditoria"), [(1,)])
                    reaberto.fechar()

    def test_auditoria_atomica_sucesso_id_real_commit_unico(self):
        self._auditoria_atomica("sucesso")

    def test_auditoria_atomica_falha_antes_insert(self):
        self._auditoria_atomica("antes")

    def test_auditoria_atomica_falha_depois_insert(self):
        self._auditoria_atomica("depois")

    def test_auditoria_atomica_interrupcao(self):
        self._auditoria_atomica("interrupcao")

    def test_auditoria_atomica_falha_commit(self):
        self._auditoria_atomica("commit")

    def test_auditoria_atomica_recusa_alvo_inexistente_e_duplicado(self):
        for rota in ("padrao", "protegido"):
            with self.subTest(rota=rota):
                self.banco = self.banco.with_name(f"audit-recusa-{rota}.db")
                db = self.abrir_padrao() if rota == "padrao" else self.abrir()
                item = db.cadastrar_equipamento("BASE", "Original", "", "", auditar=True)
                with self.assertRaises(database.ErroMovimentacao):
                    db.editar_equipamento(item + 100, "Inexistente", "", "", auditar=True)
                with self.assertRaises(database.ErroMovimentacao):
                    db.remover_equipamento(item + 100, auditar=True)
                with self.assertRaises(sqlite3.IntegrityError):
                    db.cadastrar_equipamento("BASE", "Duplicado", "", "", auditar=True)
                self.assertEqual(self.query_externa("SELECT item_id,acao FROM auditoria"),
                                 [(item, "CADASTRO")])
                db.fechar()

    def _exercitar_escritas_simples(self, fase):
        """Cada método e rota usa banco isolado e falha real após execute/antes de commit."""
        for rota in ("padrao", "protegido"):
            for operacao in ("cadastro", "edicao", "notas", "auditoria", "evento"):
                with self.subTest(rota=rota, operacao=operacao, fase=fase):
                    self.banco = self.banco.with_name(f"{rota}-{operacao}-{fase}.db")
                    falha = KeyboardInterrupt("interrupção sintética") if fase == "interrupcao" else sqlite3.OperationalError("escrita sintética")
                    class Cursor(sqlite3.Cursor):
                        def execute(self, sql, parametros=()):
                            resultado = super().execute(sql, parametros)
                            if self.connection.armada and fase in ("execute", "interrupcao") and sql.lstrip().startswith(("INSERT", "UPDATE")):
                                raise falha
                            return resultado
                    class Conexao(sqlite3.Connection):
                        armada = False
                        def cursor(self):
                            return super().cursor(factory=Cursor)
                        def commit(self):
                            if self.armada and fase == "commit":
                                raise falha
                            return super().commit()
                    fabrica = self.injetar_conexao_padrao if rota == "padrao" else self.injetar_conexao
                    abrir = self.abrir_padrao if rota == "padrao" else self.abrir
                    with fabrica(Conexao):
                        db = abrir()
                    db.cadastrar_equipamento("BASE", "Original", "", "Sala")
                    item = db.obter_id_por_codigo("BASE")
                    evento = self.criar_evento(db)
                    def estado():
                        return tuple(self.query_externa("SELECT * FROM " + tabela + " ORDER BY id")
                                     for tabela in ("equipamentos", "eventos", "auditoria"))
                    antes = estado()
                    chamadas = {
                        "cadastro": lambda: db.cadastrar_equipamento("NOVO", "Novo", "", ""),
                        "edicao": lambda: db.editar_equipamento(item, "Editado", "", ""),
                        "notas": lambda: db.salvar_notas(evento, "Nova nota"),
                        "auditoria": lambda: db.registrar_auditoria("eventos", evento, "alterar"),
                        "evento": lambda: db.atualizar_evento(evento, "Editado", "Outra", "Equipe", "01/01/2000", "02/01/2000"),
                    }
                    if fase == "residual":
                        db.cursor.execute("INSERT INTO equipamentos(codigo_barras,nome,data_cadastro) VALUES ('RESIDUAL','Pendente','01/01/2000')")
                        with self.assertRaises(sqlite3.Error):
                            chamadas[operacao]()
                    else:
                        Conexao.armada = True
                        try:
                            with self.assertRaises(type(falha)) as capturada:
                                chamadas[operacao]()
                            self.assertIs(capturada.exception, falha)
                        finally:
                            Conexao.armada = False
                    self.assertEqual(estado(), antes)
                    self.assertIsNone(db.obter_id_por_codigo("RESIDUAL"))
                    # Uma operação posterior não pode confirmar a escrita falha.
                    db.cadastrar_equipamento("POSTERIOR", "Posterior", "", "")
                    self.assertEqual(self.query_externa("SELECT codigo_barras FROM equipamentos ORDER BY id"),
                                     [("BASE",), ("POSTERIOR",)])
                    self.assertEqual(self.query_externa("SELECT * FROM eventos ORDER BY id"), antes[1])
                    self.assertEqual(self.query_externa("SELECT * FROM auditoria ORDER BY id"), antes[2])
                    self.assertEqual(self.query_externa("SELECT * FROM equipamentos WHERE codigo_barras='BASE'"), antes[0])
                    # Retry explícito da mesma ação após recuperação.
                    chamadas[operacao]()
                    db.fechar()

    def test_escritas_simples_falha_apos_execute(self):
        self._exercitar_escritas_simples("execute")

    def test_escritas_simples_interrupcao_apos_execute(self):
        self._exercitar_escritas_simples("interrupcao")

    def test_escritas_simples_commit_falho_nao_vaza_para_proxima_operacao(self):
        self._exercitar_escritas_simples("commit")

    def test_escritas_simples_recusam_e_revertem_transacao_residual(self):
        self._exercitar_escritas_simples("residual")

    def test_escritas_simples_padrao_rollback_e_close_falhos_bloqueiam_acesso(self):
        class Conexao(sqlite3.Connection):
            armada = False
            def commit(self):
                if self.armada:
                    raise sqlite3.OperationalError("commit sintético")
                return super().commit()
            def rollback(self):
                if self.armada:
                    raise sqlite3.OperationalError("rollback sintético")
                return super().rollback()
            def close(self):
                if self.armada:
                    raise sqlite3.OperationalError("close sintético")
                return super().close()
        with self.injetar_conexao_padrao(Conexao):
            db = self.abrir_padrao()
        Conexao.armada = True
        try:
            with self.assertRaisesRegex(sqlite3.OperationalError, "commit sintético") as capturada:
                db.cadastrar_equipamento("FALHOU", "Pendente", "", "")
            self.assertTrue(any("Rollback falhou" in nota for nota in capturada.exception.__notes__))
            self.assertTrue(any("Fechamento pendente" in nota for nota in capturada.exception.__notes__))
            self.assertIs(db.conn, database._ACESSO_LEGADO_BLOQUEADO)
            with self.assertRaisesRegex(RuntimeError, "Conexão indisponível"):
                db.registrar_auditoria("equipamentos", 1, "alterar")
        finally:
            Conexao.armada = False
        db.fechar_para_gui()
        self.assertEqual(self.query_externa("SELECT id FROM equipamentos"), [])
        self.assertEqual(self.query_externa("SELECT id FROM auditoria"), [])

    def test_novo_com_pragmas_crud_e_ids_sem_configuracao_pessoal(self):
        with patch.object(database, "_load_env_file") as carregar, \
             patch.object(database, "get_db_path") as caminho:
            db = self.abrir()
        carregar.assert_not_called()
        caminho.assert_not_called()
        self.assertEqual(db.backend, "sqlite")
        self.assertFalse(self.banco.with_suffix(".db.lock").exists())
        db.cursor.execute("PRAGMA foreign_keys")
        self.assertEqual(db.cursor.fetchone(), (1,))
        db.cursor.execute("PRAGMA journal_mode")
        self.assertEqual(db.cursor.fetchall(), [("wal",)])
        for nome in ("cursor", "connection", "_cursor", "backup", "blobopen"):
            self.assertFalse(hasattr(db.cursor, nome), nome)

        db.cadastrar_equipamento("EQ1", "Microfone", "", "Sala")
        equipamento = db.obter_id_por_codigo("EQ1")
        db.editar_equipamento(equipamento, "Microfone 2", "Seguro", "Sala B")
        self.assertEqual(db.obter_nome_equipamento(equipamento), "Microfone 2")
        db.cadastrar_equipamento("EQ2", "Mesa", "", "Sala")
        segundo_item = db.obter_id_por_codigo("EQ2")
        db.cadastrar_equipamento("EQ3", "Cabo", "", "Sala")
        terceiro_item = db.obter_id_por_codigo("EQ3")
        primeiro = self.criar_evento(db, [equipamento, segundo_item])
        segundo = self.criar_evento(db, [terceiro_item])
        self.assertEqual((primeiro, segundo), (1, 2))
        self.assertEqual(db.contar_pendentes(segundo), 1)
        self.assertEqual(db.contar_pendentes(primeiro), 2)
        self.assertEqual(self.query_externa(
            "SELECT evento_id, equipamento_id FROM movimentacoes ORDER BY id"),
            [(primeiro, equipamento), (primeiro, segundo_item), (segundo, terceiro_item)],
        )
        db.salvar_notas(segundo, "nota")
        self.assertEqual(db.obter_notas(segundo), "nota")
        db.remover_evento(primeiro)
        self.assertIsNone(db.obter_evento(primeiro))
        db.remover_equipamento(equipamento)
        self.assertIsNone(db.obter_equipamento(equipamento))
        self.assertEqual([e[0] for e in db.listar_eventos()], [segundo])

    def test_legado_migra_colunas_preserva_registro_e_sequencia(self):
        self.criar_legado()
        db = self.abrir()
        existente = db.obter_evento(40)
        self.assertEqual(existente["local_evento"], "Não especificado")
        self.assertEqual(existente["notas"], "")
        self.assertEqual(self.criar_evento(db), 41)
        db.fechar()
        db = self.abrir()
        self.assertEqual([e[0] for e in db.listar_eventos()], [41, 40])

    def test_ddl_legado_e_protegido_criam_mesmo_esquema(self):
        db = self.abrir()
        db.fechar()
        sql = "SELECT name, sql FROM sqlite_schema ORDER BY name"
        esperado = self.query_externa(sql)
        self.banco = self.banco.with_name("padrao.db")
        with patch.object(database, "_load_env_file") as carregar, \
             patch.object(database, "get_db_path", return_value=str(self.banco)), \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "sqlite"}, clear=True), \
             patch.object(protegido, "abrir_conexao_operacional") as fabrica:
            padrao = database.Database()
        self.addCleanup(padrao.fechar)
        carregar.assert_called_once_with()
        fabrica.assert_not_called()
        self.assertIsInstance(padrao.conn, sqlite3.Connection)
        self.assertTrue(self.banco.with_suffix(".db.lock").exists())
        self.assertEqual(self.query_externa(sql), esperado)

    def test_segundo_alter_falho_reverte_migracao_e_libera(self):
        self.criar_legado()

        class CursorFalho(sqlite3.Cursor):
            def execute(self, sql, params=()):
                if sql.startswith("ALTER TABLE eventos ADD COLUMN notas"):
                    raise sqlite3.OperationalError("alter sintético")
                return super().execute(sql, params)

        class Conexao(sqlite3.Connection):
            def cursor(self):
                return super().cursor(factory=CursorFalho)

        with self.injetar_conexao(Conexao):
            with self.assertRaisesRegex(sqlite3.OperationalError, "alter sintético"):
                self.abrir()
        colunas = {row[1] for row in self.query_externa("PRAGMA table_info(eventos)")}
        self.assertFalse({"local_evento", "notas"} & colunas)
        self.assertEqual(self.query_externa("SELECT id FROM eventos"), [(40,)])
        self.assertEqual(self.sondar(), "livre")

    def abrir_padrao(self):
        with patch.object(database, "_load_env_file"), \
             patch.object(database, "get_db_path", return_value=str(self.banco)), \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "sqlite"}, clear=True):
            db = database.Database()
        self.addCleanup(db.fechar)
        return db

    def injetar_conexao_padrao(self, tipo):
        def conectar(caminho, **opcoes):
            self.assertEqual(Path(caminho), self.banco)
            return self.conectar(caminho, factory=tipo, **opcoes)
        return patch.object(sqlite3, "connect", side_effect=conectar)

    def test_padrao_segundo_alter_falho_reverte_e_permita_reabrir(self):
        self.criar_legado()
        etapas = []
        conexoes = []

        class CursorFalho(sqlite3.Cursor):
            def execute(self, sql, params=()):
                if sql.startswith("ALTER TABLE eventos ADD COLUMN"):
                    etapas.append((sql.split()[5], self.connection.in_transaction))
                    if sql.startswith("ALTER TABLE eventos ADD COLUMN notas"):
                        raise sqlite3.OperationalError("segundo alter sintético")
                return super().execute(sql, params)

        class Conexao(sqlite3.Connection):
            def cursor(self):
                return super().cursor(factory=CursorFalho)

            def close(self):
                conexoes.append(self)
                super().close()

        with self.injetar_conexao_padrao(Conexao):
            with self.assertRaisesRegex(sqlite3.OperationalError, "segundo alter sintético"):
                self.abrir_padrao()
        self.assertEqual(etapas, [("local_evento", True), ("notas", True)])
        self.assertEqual(len(conexoes), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            conexoes[0].execute("SELECT 1")
        self.assertFalse({"local_evento", "notas"} & {
            row[1] for row in self.query_externa("PRAGMA table_info(eventos)")})
        self.assertEqual(self.query_externa("SELECT id, nome_evento FROM eventos"),
                         [(40, "Legado")])
        self.assertEqual(self.query_externa("SELECT seq FROM sqlite_sequence WHERE name='eventos'"),
                         [(40,)])

        db = self.abrir_padrao()
        self.assertEqual(db.obter_evento(40)["local_evento"], "Não especificado")
        self.assertEqual(db.obter_notas(40), "")
        self.assertEqual(self.criar_evento(db), 41)
        db.fechar()
        reaberto = self.abrir_padrao()
        self.assertEqual([e[0] for e in reaberto.listar_eventos()], [41, 40])

    def test_padrao_commit_migracao_falho_reverte_ambos_alters(self):
        self.criar_legado()
        etapas = []

        class Conexao(sqlite3.Connection):
            def commit(self):
                etapas.append(("commit", self.in_transaction))
                # O bootstrap já confirmou; falha apenas antes do commit dos ALTERs.
                if self.in_transaction:
                    raise sqlite3.OperationalError("commit da migração sintético")
                super().commit()

            def rollback(self):
                etapas.append(("rollback", self.in_transaction))
                super().rollback()

        with self.injetar_conexao_padrao(Conexao):
            with self.assertRaisesRegex(sqlite3.OperationalError, "commit da migração sintético"):
                self.abrir_padrao()
        self.assertEqual(etapas, [("commit", False), ("commit", True), ("rollback", True)])
        self.assertFalse({"local_evento", "notas"} & {
            row[1] for row in self.query_externa("PRAGMA table_info(eventos)")})
        self.assertEqual(self.query_externa("SELECT id, nome_evento FROM eventos"),
                         [(40, "Legado")])
        db = self.abrir_padrao()
        self.assertEqual(self.criar_evento(db), 41)

    def test_padrao_interrupcao_migracao_preserva_coluna_preexistente(self):
        self.criar_legado()
        with closing(self.conectar(self.banco)) as conn:
            conn.execute("ALTER TABLE eventos ADD COLUMN local_evento TEXT NOT NULL DEFAULT 'Sala'")
            conn.execute("UPDATE eventos SET local_evento='Sala histórica' WHERE id=40")
            conn.commit()
        interrupcao = KeyboardInterrupt("migração interrompida após escrita")
        etapas = []

        class CursorFalho(sqlite3.Cursor):
            def execute(self, sql, params=()):
                resultado = super().execute(sql, params)
                if sql.startswith("ALTER TABLE eventos ADD COLUMN"):
                    etapas.append(sql.split()[5])
                    raise interrupcao
                return resultado

        class Conexao(sqlite3.Connection):
            def cursor(self):
                return super().cursor(factory=CursorFalho)

        with self.injetar_conexao_padrao(Conexao):
            with self.assertRaises(KeyboardInterrupt) as capturada:
                self.abrir_padrao()
        self.assertIs(capturada.exception, interrupcao)
        self.assertEqual(etapas, ["notas"])
        self.assertNotIn("notas", {row[1] for row in self.query_externa("PRAGMA table_info(eventos)")})
        self.assertEqual(self.query_externa("SELECT id, local_evento FROM eventos"),
                         [(40, "Sala histórica")])
        db = self.abrir_padrao()
        self.assertEqual(db.obter_evento(40)["local_evento"], "Sala histórica")
        self.assertEqual(db.obter_notas(40), "")

    def test_padrao_duas_inicializacoes_serializam_inspecao_e_alters(self):
        from concurrent.futures import ThreadPoolExecutor

        self.criar_legado()
        # Evita confundir disputa da migração com a primeira conversão do journal.
        with closing(self.conectar(self.banco)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        chegada = threading.Barrier(2, timeout=10)
        segunda_tentativa = threading.Event()
        mutex = threading.Lock()
        tentativas = []
        alters = []
        inspecoes = []
        original = database.Database._atualizar_estrutura

        def migrar(db):
            # As duas conexões já passaram pelo bootstrap; a disputa é real no SQLite.
            chegada.wait()
            return original(db)

        class CursorObservado(sqlite3.Cursor):
            def execute(self, sql, params=()):
                if sql == "BEGIN IMMEDIATE":
                    with mutex:
                        tentativas.append(threading.get_ident())
                        if len(tentativas) == 2:
                            segunda_tentativa.set()
                    resultado = super().execute(sql, params)
                    if not segunda_tentativa.wait(10):
                        raise AssertionError("segunda tentativa de BEGIN ausente")
                    return resultado
                if sql == "PRAGMA table_info(eventos)":
                    with mutex:
                        inspecoes.append(self.connection.in_transaction)
                if sql.startswith("ALTER TABLE eventos ADD COLUMN"):
                    with mutex:
                        alters.append(sql.split()[5])
                return super().execute(sql, params)

        class Conexao(sqlite3.Connection):
            def cursor(self):
                return super().cursor(factory=CursorObservado)

        def abrir_e_fechar():
            db = database.Database()
            try:
                return db.obter_evento(40)["local_evento"], db.obter_notas(40)
            finally:
                db.fechar()

        with patch.object(database, "_load_env_file"), \
             patch.object(database, "get_db_path", return_value=str(self.banco)), \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "sqlite"}, clear=True), \
             patch.object(database.Database, "_atualizar_estrutura", migrar), \
             self.injetar_conexao_padrao(Conexao), ThreadPoolExecutor(max_workers=2) as pool:
            tarefas = [pool.submit(abrir_e_fechar) for _ in range(2)]
            self.assertEqual([t.result(timeout=45) for t in tarefas],
                             [("Não especificado", ""), ("Não especificado", "")])
        self.assertEqual(len(set(tentativas)), 2)
        self.assertEqual(inspecoes, [True] * 4)
        self.assertEqual(alters, ["local_evento", "notas"])
        self.assertEqual(self.query_externa("SELECT id, nome_evento FROM eventos"),
                         [(40, "Legado")])
        db = self.abrir_padrao()
        self.assertEqual(self.criar_evento(db), 41)

    def test_rollback_evento_com_falha_sqlite_ou_iterador_python(self):
        db = self.abrir()
        db.cadastrar_equipamento("EQ1", "Mesa", "", "")
        equipamento = db.obter_id_por_codigo("EQ1")

        def itens():
            yield equipamento
            raise ValueError("iterador sintético")

        db.cadastrar_equipamento("EQ2", "Cabo", "", "")
        segundo_item = db.obter_id_por_codigo("EQ2")
        db.cursor.execute(f"""
            CREATE TRIGGER impedir_segunda_saida BEFORE INSERT ON movimentacoes
            WHEN NEW.equipamento_id = {segundo_item} AND EXISTS (
                SELECT 1 FROM movimentacoes WHERE evento_id = NEW.evento_id
                AND equipamento_id = {equipamento} AND tipo = 'saida'
            )
            BEGIN SELECT RAISE(ABORT, 'falha sintética após a primeira saída'); END
        """)
        for valores, erro in (([equipamento, segundo_item], sqlite3.IntegrityError),
                              (itens(), ValueError)):
            with self.subTest(erro=erro.__name__), self.assertRaises(erro):
                self.criar_evento(db, valores)
            self.assertEqual(db.listar_eventos(), [])
            self.assertEqual(self.query_externa("SELECT id FROM movimentacoes"), [])
        self.assertIsInstance(self.criar_evento(db, [equipamento]), int)

    def test_falha_na_escrita_composta_implicita_reverte_primeiro_delete(self):
        db = self.abrir()
        db.cadastrar_equipamento("EQ1", "Mesa", "", "")
        equipamento = db.obter_id_por_codigo("EQ1")
        evento = self.criar_evento(db, [equipamento])
        db.registrar_retorno(evento, "EQ1")
        db.cursor.execute("""
            CREATE TRIGGER impedir_retorno BEFORE DELETE ON movimentacoes
            WHEN OLD.tipo='retorno' BEGIN SELECT RAISE(ABORT, 'falha sintética'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            db.remover_equipamento_evento(evento, equipamento)
        self.assertEqual(self.query_externa("SELECT tipo FROM movimentacoes ORDER BY id"),
                         [("saida",), ("retorno",)])
        self.assertEqual(db.contar_pendentes(evento), 0)

    def test_falha_connect_acontece_sob_lock_e_libera_sem_fallback(self):
        def falhar(*args, **kwargs):
            self.assertEqual(self.sondar(), "ocupado")
            raise sqlite3.OperationalError("connect sintético")
        with patch.object(protegido.sqlite3, "connect", side_effect=falhar) as conectar:
            with self.assertRaisesRegex(sqlite3.OperationalError, "connect sintético"):
                self.abrir()
        conectar.assert_called_once()
        self.assertFalse(self.banco.exists())
        self.assertEqual(self.sondar(), "livre")

    def test_falhas_de_inicializacao_fecham_recursos_antes_de_liberar(self):
        teste = self
        for etapa in ("cursor", "pragma", "ddl", "commit"):
            with self.subTest(etapa=etapa):
                fechamentos = []
                self.banco = self.banco.with_name(etapa + ".db")

                class CursorFalho(sqlite3.Cursor):
                    def execute(self, sql, params=()):
                        if etapa == "pragma" and sql == "PRAGMA journal_mode = WAL":
                            raise sqlite3.OperationalError(etapa)
                        return super().execute(sql, params)

                    def executescript(self, sql):
                        if etapa == "ddl":
                            raise sqlite3.OperationalError(etapa)
                        return super().executescript(sql)

                class Conexao(sqlite3.Connection):
                    def cursor(self):
                        if etapa == "cursor":
                            raise sqlite3.OperationalError(etapa)
                        return super().cursor(factory=CursorFalho)

                    def commit(self):
                        if etapa == "commit":
                            raise sqlite3.OperationalError(etapa)
                        super().commit()

                    def close(self):
                        fechamentos.append(teste.sondar())
                        super().close()

                with self.injetar_conexao(Conexao):
                    with self.assertRaisesRegex(sqlite3.OperationalError, etapa):
                        self.abrir()
                self.assertEqual(fechamentos, ["ocupado"])
                self.assertEqual(self.sondar(), "livre")

    def test_commit_falho_reverte_escrita_e_close_nao_confirma_pendentes(self):
        class Conexao(sqlite3.Connection):
            falhar_commit = False

            def commit(self):
                if self.falhar_commit:
                    raise sqlite3.OperationalError("commit sintético")
                super().commit()

        with self.injetar_conexao(Conexao):
            db = self.abrir()
        Conexao.falhar_commit = True
        with self.assertRaisesRegex(sqlite3.OperationalError, "commit sintético"):
            db.cadastrar_equipamento("EQ1", "Mesa", "", "")
        self.assertIsNone(db.obter_id_por_codigo("EQ1"))
        self.assertEqual(self.sondar(), "ocupado")
        db.cursor.execute("INSERT INTO equipamentos (codigo_barras, nome, data_cadastro) "
                          "VALUES ('PENDENTE', 'Mesa', '01/01/2000')")
        db.fechar()
        self.assertEqual(self.query_externa("SELECT id FROM equipamentos"), [])
        self.assertEqual(self.sondar(), "livre")

    def test_rollback_e_close_falhos_invalidam_acesso_e_retem_lock(self):
        class Conexao(sqlite3.Connection):
            falhar = False

            def commit(self):
                if self.falhar:
                    raise sqlite3.OperationalError("commit sintético")
                super().commit()

            def rollback(self):
                if self.falhar:
                    raise sqlite3.OperationalError("rollback sintético")
                super().rollback()

            def close(self):
                if self.falhar:
                    raise sqlite3.OperationalError("close sintético")
                super().close()

        with self.injetar_conexao(Conexao):
            db = self.abrir()
        Conexao.falhar = True
        try:
            with self.assertRaisesRegex(sqlite3.OperationalError, "close sintético") as erro:
                db.cadastrar_equipamento("EQ1", "Mesa", "", "")
            self.assertEqual(str(erro.exception.__context__), "rollback sintético")
            self.assertEqual(str(erro.exception.__context__.__context__), "commit sintético")
            self.assertEqual(self.sondar(), "ocupado")
            with self.assertRaisesRegex(RuntimeError, "conexao_protegida_encerrada"):
                db.listar_equipamentos()
        finally:
            Conexao.falhar = False
        db.fechar()
        self.assertEqual(self.query_externa("SELECT id FROM equipamentos"), [])
        self.assertEqual(self.sondar(), "livre")

    def test_interrupcao_adaptador_protegido_preserva_erro_e_fechar_retoma_lock(self):
        interrupcao = KeyboardInterrupt("interrupção sintética")

        class Cursor(sqlite3.Cursor):
            def execute(self, sql, parametros=()):
                if self.connection.falhar and "UPDATE eventos SET status" in sql:
                    raise interrupcao
                return super().execute(sql, parametros)

        class Conexao(sqlite3.Connection):
            falhar = False

            def cursor(self):
                return super().cursor(factory=Cursor)

            def rollback(self):
                if self.falhar:
                    raise sqlite3.OperationalError("rollback sintético")
                return super().rollback()

            def close(self):
                if self.falhar:
                    raise sqlite3.OperationalError("close sintético")
                return super().close()

        with self.injetar_conexao(Conexao):
            db = self.abrir()
        db.cadastrar_equipamento("EQ1", "Mesa", "", "")
        item = db.obter_id_por_codigo("EQ1")
        evento = self.criar_evento(db, [item])
        Conexao.falhar = True
        try:
            with self.assertRaises(KeyboardInterrupt) as capturada:
                db.registrar_retorno(evento, "EQ1")
            self.assertIs(capturada.exception, interrupcao)
            self.assertEqual(self.sondar(), "ocupado")
            with self.assertRaisesRegex(RuntimeError, "conexao_protegida_encerrada"):
                db.cadastrar_equipamento("EQ2", "Não grava", "", "")
            with self.assertRaisesRegex(sqlite3.OperationalError, "close sintético"):
                db.fechar_para_gui()
        finally:
            Conexao.falhar = False
        db.fechar_para_gui()
        self.assertEqual(self.sondar(), "livre")
        self.assertEqual(self.query_externa("SELECT status FROM eventos"), [("Agendado",)])
        self.assertEqual(self.query_externa("SELECT tipo FROM movimentacoes"), [("saida",)])
        self.assertEqual(self.query_externa("SELECT codigo_barras FROM equipamentos"), [("EQ1",)])

    def test_resultados_destacados_nao_retem_leitura_wal_ate_fechar(self):
        db = self.abrir()
        self.criar_evento(db)
        self.criar_evento(db)
        db.cursor.execute("SELECT id FROM eventos ORDER BY id")
        self.assertEqual(db.cursor.fetchone(), (1,))
        self.assertEqual(self.sondar("checkpoint"), [0, 0, 0])
        self.assertEqual(self.sondar(), "ocupado")
        self.assertEqual(db.cursor.fetchall(), [(2,)])
        db.fechar()
        db.fechar()
        self.assertEqual(self.sondar(), "livre")
        for comando in (db.cursor.fetchone, db.listar_eventos, db.conn.commit):
            with self.assertRaisesRegex(RuntimeError, "conexao_protegida_encerrada"):
                comando()

    def test_manutencao_exclusiva_impede_connect_em_outro_processo(self):
        with adquirir_manutencao(backend="sqlite", banco=self.banco):
            self.assertEqual(self.sondar("abrir"), "ocupado")
            self.assertFalse(self.banco.exists())
            self.assertFalse(self.banco.with_suffix(".db.lock").exists())

    def test_outra_thread_nao_executa_nem_invalida_a_sessao(self):
        db = self.abrir()
        erros = []

        def usar():
            for comando in (lambda: self.criar_evento(db), db.fechar, db.cursor.fetchall):
                try:
                    comando()
                except RuntimeError as erro:
                    erros.append(str(erro))

        thread = threading.Thread(target=usar)
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(erros, ["conexao_protegida_thread_incorreta"] * 3)
        self.assertEqual(self.sondar(), "ocupado")
        db.cadastrar_equipamento("EQ1", "Mesa", "", "")
        equipamento = db.obter_id_por_codigo("EQ1")
        with self.assertRaises(database.ErroMovimentacao) as erro:
            self.criar_evento(db, [equipamento, -1])
        self.assertEqual(erro.exception.codigo, "equipamento_inexistente")
        self.assertEqual(db.listar_eventos(), [])
        self.assertEqual(self.query_externa("SELECT id FROM movimentacoes"), [])
        self.assertIsInstance(self.criar_evento(db, [equipamento]), int)


class MigracaoOrigemSQLiteTests(unittest.TestCase):
    def setUp(self):
        temporario = tempfile.TemporaryDirectory(prefix="seagbh-migracao-origem-")
        self.addCleanup(temporario.cleanup)
        self.addCleanup(self.assertEqual, protegido._SESSOES_ABERTAS,
                        protegido._SESSOES_ABERTAS.copy())
        self.banco = Path(temporario.name).resolve() / "origem #%.db"
        from tools import migrar_sqlite_para_postgres as migracao
        self.migracao = migracao
        self.args = Namespace(sqlite_path=str(self.banco), pg_host="sintetico.invalid",
                              pg_port=5432, pg_db="sintetico", pg_user="teste",
                              pg_schema="equipalvo_migracao_teste",
                              confirmar_homologacao=True, truncate=False)
        self.pg = MagicMock()
        self.pg.autocommit = False
        self.cur = self.pg.cursor.return_value.__enter__.return_value
        self.cur.fetchone.return_value = ("sintetico", "teste", "teste", "off")
        self.conectar_pg = Mock(return_value=self.pg)
        self.addCleanup(self._verificar_livre)

    def _verificar_livre(self):
        with adquirir_manutencao(backend="sqlite", banco=self.banco, prazo=0):
            pass

    def _criar(self):
        db = database.Database(banco_sqlite_protegido=self.banco)
        try:
            db.cadastrar_equipamento("A", "Mesa", "", "")
        finally:
            db.fechar()

    def _migrar(self):
        with redirect_stdout(StringIO()):
            return self.migracao.migrar(self.args, conectar_postgres=self.conectar_pg,
                                         senha_postgres="nao-real")

    def test_origem_explicita_sem_default(self):
        destino = ["--pg-host", self.args.pg_host, "--pg-port", str(self.args.pg_port),
                   "--pg-db", self.args.pg_db, "--pg-user", self.args.pg_user,
                   "--pg-schema", self.args.pg_schema, "--confirmar-homologacao"]
        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as erro:
                self.migracao.parse_args(destino)
            self.assertEqual(erro.exception.code, 2)
            self.assertEqual(self.migracao.parse_args(
                destino + ["--sqlite-path", str(self.banco)]).sqlite_path, str(self.banco))
            with self.assertRaises(SystemExit):
                self.migracao.parse_args(destino + ["--sqlite-path", str(self.banco), "--truncate"])
        self.conectar_pg.assert_not_called()

    def test_origem_ausente_e_ocupada_nao_abrem_destino(self):
        with self.assertRaises(sqlite3.OperationalError):
            self._migrar()
        self.assertFalse(self.banco.exists())
        from src.core.barreira_sqlite import ErroBarreira
        with adquirir_manutencao(backend="sqlite", banco=self.banco, prazo=0), \
             patch.object(sqlite3, "connect") as conectar:
            with self.assertRaises(ErroBarreira):
                self._migrar()
            conectar.assert_not_called()
        self.conectar_pg.assert_not_called()

    def test_projecao_invalida_recusada_antes_do_destino(self):
        with closing(sqlite3.connect(self.banco)) as conn:
            conn.execute("CREATE TABLE equipamentos (id INTEGER)")
            conn.commit()
        antes = self.banco.read_bytes()
        with self.assertRaises(sqlite3.DatabaseError):
            self._migrar()
        self.conectar_pg.assert_not_called()
        self.assertEqual(self.banco.read_bytes(), antes)

    def test_snapshot_global_uri_ro_e_concessao_ate_fim_da_leitura(self):
        self._criar()
        conectar = sqlite3.connect
        insercoes = {}
        def inserir(sql, rows):
            insercoes[sql] = list(rows)
            if 'INSERT INTO "equipalvo_migracao_teste".equipamentos ' in sql:
                # Após ler a primeira tabela, outro escritor confirma
                # evento e equipamento. O snapshot não pode misturar versões.
                with closing(conectar(self.banco)) as escritor:
                    escritor.execute("INSERT INTO equipamentos "
                                     "(codigo_barras,nome,data_cadastro) VALUES ('B','Cadeira','hoje')")
                    escritor.execute("INSERT INTO eventos "
                                     "(nome_evento,responsavel,data_inicio,data_fim) "
                                     "VALUES ('Novo','Teste','01/01/2030','02/01/2030')")
                    escritor.commit()
                resultado = subprocess.run(
                    [sys.executable, "-B", "-c", _SONDA, str(self.banco), "manutencao"],
                    capture_output=True, text=True, check=True, timeout=15)
                self.assertEqual(json.loads(resultado.stdout), "ocupado")
        self.cur.executemany.side_effect = inserir
        self.pg.commit.side_effect = self._verificar_livre
        with patch.object(sqlite3, "connect", wraps=conectar) as abrir:
            self.assertEqual(self._migrar(), 1)
            self.assertEqual(abrir.call_args.args[0], self.banco.as_uri() + "?mode=ro")
            self.assertTrue(abrir.call_args.kwargs["uri"])
        self.assertEqual(len(insercoes), 1)
        with closing(conectar(self.banco)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM eventos").fetchone(), (1,))
            self.assertEqual(conn.execute("SELECT count(*) FROM equipamentos").fetchone(), (2,))
        self.pg.commit.assert_called_once_with()
        self.pg.rollback.assert_not_called()
        self.pg.close.assert_called_once_with()

    def test_falha_conexao_pg_libera_origem(self):
        self._criar()
        self.conectar_pg.side_effect = RuntimeError("destino indisponível")
        with self.assertRaisesRegex(RuntimeError, "destino indisponível"):
            self._migrar()
        self._verificar_livre()

    def test_falha_cursor_ou_carga_pg_libera_origem(self):
        self._criar()
        for ponto in ("cursor", "carga"):
            with self.subTest(ponto=ponto):
                self.pg.reset_mock()
                self.pg.cursor.side_effect = RuntimeError("cursor") if ponto == "cursor" else None
                self.cur.executemany.side_effect = RuntimeError("carga") if ponto == "carga" else None
                with self.assertRaisesRegex(RuntimeError, ponto):
                    self._migrar()
                self.pg.rollback.assert_called_once_with()
                self.pg.commit.assert_not_called()
                self.pg.close.assert_called_once_with()
                self._verificar_livre()

    def test_falha_fechamento_origem_impede_commit_normal_pg(self):
        self._criar()
        fechar = protegido.ConexaoSQLiteProtegida.fechar
        pendentes = []
        def falhar(sessao):
            pendentes.append(sessao)
            raise RuntimeError("fechamento pendente")
        try:
            with patch.object(protegido.ConexaoSQLiteProtegida, "fechar", falhar):
                with self.assertRaisesRegex(RuntimeError, "fechamento pendente"):
                    self._migrar()
            self.pg.rollback.assert_called_once_with()
            self.pg.commit.assert_not_called()
            self.pg.close.assert_called_once_with()
            self.assertEqual(len(pendentes), 1)
        finally:
            for sessao in pendentes:
                fechar(sessao)
        self._verificar_livre()


    def test_destino_invalido_ou_destrutivo_recusa_antes_de_io(self):
        for campo, valor in (("truncate", True), ("confirmar_homologacao", False),
                             ("pg_schema", "public"), ("pg_schema", "equipalvo_migracao_x; DROP"),
                             ("pg_host", "a,b"), ("pg_db", "host=outro"), ("pg_port", 0)):
            with self.subTest(campo=campo, valor=valor), \
                 patch.object(self.args, campo, valor), \
                 patch.object(self.migracao, "abrir_conexao_operacional") as abrir:
                with self.assertRaises(self.migracao.ErroMigracao):
                    self._migrar()
                abrir.assert_not_called()
        self.conectar_pg.assert_not_called()

    def test_libpq_implicito_e_argumento_sensivel_recusados(self):
        for chave in ("PGHOSTADDR", "PGSERVICE"):
            with self.subTest(chave=chave), \
                 patch.dict(os.environ, {chave: "desvio-sintetico"}), \
                 patch.object(self.migracao, "abrir_conexao_operacional") as abrir:
                with self.assertRaisesRegex(self.migracao.ErroMigracao,
                                            "configuracao_libpq_implicita"):
                    self._migrar()
                abrir.assert_not_called()
        self.conectar_pg.assert_not_called()
        destino = ["--pg-host", self.args.pg_host, "--pg-port", str(self.args.pg_port),
                   "--pg-db", self.args.pg_db, "--pg-user", self.args.pg_user,
                   "--pg-schema", self.args.pg_schema, "--confirmar-homologacao",
                   "--sqlite-path", str(self.banco), "--pg-password", "segredo-sintetico"]
        saida = StringIO()
        with redirect_stderr(saida), self.assertRaises(SystemExit):
            self.migracao.parse_args(destino)
        self.assertNotIn("segredo-sintetico", saida.getvalue())

    def test_destino_explicitamente_novo_e_identidade_conferida(self):
        self._criar()
        self.assertEqual(self._migrar(), 1)
        opcoes = self.conectar_pg.call_args.kwargs
        self.assertEqual(opcoes["host"], self.args.pg_host)
        self.assertEqual(opcoes["dbname"], self.args.pg_db)
        self.assertEqual(opcoes["sslmode"], "verify-full")
        self.assertEqual(opcoes["gssencmode"], "disable")
        comandos = [c.args[0] for c in self.cur.execute.call_args_list]
        self.assertIn('CREATE SCHEMA "equipalvo_migracao_teste"', comandos)
        self.assertEqual(sum(x.startswith('CREATE TABLE "equipalvo_migracao_teste".')
                             for x in comandos), 5)
        self.assertFalse(any("IF NOT EXISTS" in x or "TRUNCATE" in x or "setval" in x
                             for x in comandos))
        self.assertTrue(all('REFERENCES "equipalvo_migracao_teste".' in x
                            for x in comandos if "REFERENCES" in x))
        self.pg.commit.assert_called_once_with()
        self.pg.rollback.assert_not_called()

    def test_identidade_divergente_e_autocommit_recusam_ddl(self):
        self._criar()
        for identidade, autocommit in ((("outro", "teste", "teste", "off"), False),
                                        (("sintetico", "teste", "outro", "off"), False),
                                        (("sintetico", "teste", "teste", "on"), False),
                                        (("sintetico", "teste", "teste", "off"), True)):
            with self.subTest(identidade=identidade, autocommit=autocommit):
                self.pg.reset_mock()
                self.pg.autocommit = autocommit
                self.cur.fetchone.return_value = identidade
                with self.assertRaises(self.migracao.ErroMigracao):
                    self._migrar()
                self.assertFalse(any(c.args[0].startswith("CREATE")
                                     for c in self.cur.execute.call_args_list))
                self.pg.rollback.assert_called_once_with()
                self.pg.commit.assert_not_called()
                self.pg.close.assert_called_once_with()

    def test_schema_existente_nao_reutilizado(self):
        self._criar()
        def executar(sql):
            if sql.startswith("CREATE SCHEMA"):
                raise RuntimeError("schema existente")
        self.cur.execute.side_effect = executar
        with self.assertRaisesRegex(RuntimeError, "schema existente"):
            self._migrar()
        self.assertFalse(any(c.args[0].startswith("CREATE TABLE")
                             for c in self.cur.execute.call_args_list))
        self.cur.executemany.assert_not_called()
        self.pg.rollback.assert_called_once_with()
        self.pg.commit.assert_not_called()

    def test_sequencia_preserva_marca_historica_e_vazia(self):
        self._criar()
        with closing(sqlite3.connect(self.banco)) as conn:
            conn.execute("INSERT INTO equipamentos (id,codigo_barras,nome,data_cadastro) "
                         "VALUES (40,'B','Cadeira','hoje')")
            conn.execute("DELETE FROM equipamentos WHERE id=40")
            conn.commit()
        self.assertEqual(self._migrar(), 1)
        comandos = [c.args[0] for c in self.cur.execute.call_args_list]
        self.assertIn('ALTER SEQUENCE "equipalvo_migracao_teste".equipamentos_id_seq RESTART WITH 41',
                      comandos)
        self.assertIn('ALTER SEQUENCE "equipalvo_migracao_teste".eventos_id_seq RESTART WITH 1',
                      comandos)
        self.assertEqual(sum(x.startswith("ALTER SEQUENCE") for x in comandos), 5)

    def test_sequencia_esgotada_recusa_antes_de_pg(self):
        self._criar()
        with closing(sqlite3.connect(self.banco)) as conn:
            conn.execute("UPDATE sqlite_sequence SET seq=2147483647 WHERE name='equipamentos'")
            conn.commit()
        with self.assertRaisesRegex(self.migracao.ErroMigracao, "sequencia_origem_invalida"):
            self._migrar()
        self.conectar_pg.assert_not_called()

    def test_falhas_de_leitura_tardia_ddl_e_sequencia_impedem_commit(self):
        self._criar()
        for fase in ("leitura", "ddl", "sequencia"):
            with self.subTest(fase=fase):
                self.pg.reset_mock()
                original = self.migracao._rows_from_sqlite
                def ler(origem, tabela, colunas):
                    if fase == "leitura" and tabela == "auditoria":
                        raise sqlite3.OperationalError("leitura tardia")
                    return original(origem, tabela, colunas)
                def executar(sql):
                    if fase == "ddl" and sql.startswith("CREATE TABLE") and ".auditoria " in sql:
                        raise RuntimeError("ddl tardio")
                    if fase == "sequencia" and sql.startswith("ALTER SEQUENCE") and ".auditoria_id_seq " in sql:
                        raise RuntimeError("sequencia tardia")
                self.cur.execute.side_effect = executar
                with patch.object(self.migracao, "_rows_from_sqlite", side_effect=ler):
                    with self.assertRaises((sqlite3.OperationalError, RuntimeError)):
                        self._migrar()
                self.pg.rollback.assert_called_once_with()
                self.pg.commit.assert_not_called()
                self.pg.close.assert_called_once_with()
                self._verificar_livre()
        # A leitura da origem não se converteu em alteração de dados.
        with closing(sqlite3.connect(self.banco.as_uri()+"?mode=ro", uri=True)) as conn:
            with closing(conn.execute("SELECT codigo_barras FROM equipamentos")) as cursor:
                self.assertEqual(cursor.fetchall(), [("A",)])

    def test_interrupcao_no_commit_e_close_falho_preservam_ambiguidade(self):
        self._criar()
        self.pg.commit.side_effect = KeyboardInterrupt("resposta interrompida")
        self.pg.close.side_effect = OSError("close")
        with self.assertRaisesRegex(self.migracao.ErroMigracao,
                                    "commit_destino_indeterminado") as erro:
            self._migrar()
        self.assertIn("fechamento_destino_nao_confirmado", erro.exception.__notes__)
        self.pg.commit.assert_called_once_with()
        self.pg.rollback.assert_not_called()
        self.pg.close.assert_called_once_with()
        self.conectar_pg.assert_called_once()
        self._verificar_livre()

    def test_commit_ambiguo_sem_retry_ou_alegacao_de_rollback(self):
        self._criar()
        self.pg.commit.side_effect = OSError("resposta perdida")
        with self.assertRaisesRegex(self.migracao.ErroMigracao, "commit_destino_indeterminado"):
            self._migrar()
        self.pg.commit.assert_called_once_with()
        self.pg.rollback.assert_not_called()
        self.pg.close.assert_called_once_with()
        self.conectar_pg.assert_called_once()
        self._verificar_livre()

    def test_rollback_falho_e_fechamento_apos_commit_sao_distintos(self):
        self._criar()
        self.cur.executemany.side_effect = RuntimeError("carga")
        self.pg.rollback.side_effect = OSError("rollback")
        with self.assertRaisesRegex(self.migracao.ErroMigracao, "rollback_destino_nao_confirmado"):
            self._migrar()
        self.pg.commit.assert_not_called()
        self.pg.close.assert_called_once_with()
        self.pg.reset_mock()
        self.cur.executemany.side_effect = None
        self.pg.rollback.side_effect = None
        self.pg.close.side_effect = OSError("close")
        # Uma exceção já tratada pelo chamador não pertence à migração.
        try:
            raise ValueError("contexto externo")
        except ValueError as externa:
            with self.assertRaisesRegex(self.migracao.ErroMigracao,
                                        "commit_confirmado_fechamento_destino_pendente"):
                self._migrar()
            self.assertFalse(getattr(externa, "__notes__", ()))
        self.pg.commit.assert_called_once_with()
        self.pg.rollback.assert_not_called()
        self._verificar_livre()


class DatabasePostgresTests(unittest.TestCase):
    def test_auditoria_atomica_opt_in_recusada_no_postgres_sem_sql(self):
        db = database.Database.__new__(database.Database)
        db.backend = "postgres"
        db.conn = Mock()
        db.cursor = Mock()
        for acao in (
            lambda: db.cadastrar_equipamento("EQ", "Mesa", "", "", auditar=True),
            lambda: db.editar_equipamento(1, "Mesa", "", "", auditar=True),
            lambda: db.remover_equipamento(1, auditar=True),
            lambda: db.criar_evento("Evento", "Sala", "Equipe", "01/01/2000",
                                   "02/01/2000", [], auditar=True),
        ):
            with self.assertRaisesRegex(RuntimeError, "apenas no SQLite"):
                acao()
        self.assertEqual(db.conn.mock_calls, [])
        self.assertEqual(db.cursor.mock_calls, [])

    def test_escritas_simples_postgres_preservam_sql_commit_e_recuperacao(self):
        db = database.Database.__new__(database.Database)
        db.backend = "postgres"
        db._sqlite_protegido = False
        db.conn = Mock()
        bruto = Mock()
        db.cursor = database._CompatCursor(bruto, "postgres")
        acoes = (
            lambda: db.cadastrar_equipamento("EQ", "Mesa", "", ""),
            lambda: db.editar_equipamento(1, "Mesa", "", ""),
            lambda: db.salvar_notas(1, "Nota"),
            lambda: db.registrar_auditoria("eventos", 1, "alterar"),
            lambda: db.atualizar_evento(1, "Evento", "Sala", "Equipe", "01/01/2000", "02/01/2000"),
        )
        for acao in acoes:
            acao()
        self.assertEqual(db.conn.commit.call_count, 5)
        self.assertEqual(bruto.execute.call_count, 5)
        self.assertTrue(all("%s" in chamada.args[0] for chamada in bruto.execute.call_args_list))
        bruto.execute.side_effect = RuntimeError("falha PostgreSQL sintética")
        for acao in acoes:
            with self.assertRaisesRegex(RuntimeError, "falha PostgreSQL sintética"):
                acao()
        db.conn.rollback.assert_called_once_with()
        self.assertEqual(db.conn.commit.call_count, 5)

    def test_caminho_padrao_preserva_ddl_placeholders_id_transacao_e_fechamento(self):
        driver = Mock()
        conexao = driver.connect.return_value
        cursor = conexao.cursor.return_value
        cursor.fetchone.side_effect = [
            (1,), (1,),  # duas verificações de coluna na inicialização
            ("read committed",), (7,), (8,), (73,),
            ("read committed",), (7,), (8,), (74,),
        ]
        estados = [
            (item, f"EQ{item}", "Mesa", "", "", "25/11/2026",
             0, None, None, None, None, None, None, None, None)
            for item in (7, 8)
        ]
        cursor.fetchall.side_effect = [
            [estados[0]], [estados[1]], [estados[0]], [estados[1]],
        ]

        with patch.object(database, "psycopg", driver), \
             patch.object(database, "_load_env_file"), \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "postgresql"}, clear=True), \
             patch.object(protegido, "abrir_conexao_operacional") as fabrica, \
             patch.object(sqlite3, "connect") as sqlite_connect:
            db = database.Database()
            self.assertIs(db.conn, conexao)
            self.assertEqual(db.backend, "postgres")
            self.assertEqual(db.criar_evento("Evento", "Sala", "Equipe", "01/03/2026", "02/03/2026", [8, 7]), 73)
            chamadas = cursor.execute.call_args_list
            sqls = [call.args[0] for call in chamadas]
            self.assertTrue(any("id SERIAL PRIMARY KEY" in sql for sql in sqls))
            self.assertNotIn("BEGIN IMMEDIATE", sqls)
            self.assertTrue(any("RETURNING id" in sql and "%s" in sql for sql in sqls))
            self.assertTrue(any(call.args[1][:2] == (73, 7)
                                for call in chamadas if "INSERT INTO movimentacoes" in call.args[0]))
            isolamento = sqls.index("SHOW transaction_isolation")
            travas = [(i, call.args[1]) for i, call in enumerate(chamadas)
                      if "FOR UPDATE" in call.args[0]]
            estados_lidos = [(i, call.args[1]) for i, call in enumerate(chamadas)
                             if "WITH itens AS" in call.args[0]]
            self.assertEqual([params for _, params in travas], [(7,), (8,)])
            self.assertEqual([params for _, params in estados_lidos], [(7,), (8,)])
            self.assertLess(isolamento, travas[0][0])
            for (i_trava, _), (i_estado, _) in zip(travas, estados_lidos, strict=True):
                self.assertLess(i_trava, i_estado)
            self.assertEqual(conexao.commit.call_count, 3)

            def falhar_movimentacao(sql, *args):
                if "INSERT INTO movimentacoes" in sql:
                    raise RuntimeError("falha PostgreSQL sintética")

            cursor.execute.side_effect = falhar_movimentacao
            with self.assertRaisesRegex(RuntimeError, "falha PostgreSQL sintética"):
                db.criar_evento("Evento", "Sala", "Equipe", "01/03/2026", "02/03/2026", [8, 7])
            conexao.rollback.assert_called_once_with()
            self.assertEqual(conexao.commit.call_count, 3)
            db.fechar()
        driver.connect.assert_called_once()
        conexao.close.assert_called_once_with()
        self.assertEqual(conexao.commit.call_count, 3)
        fabrica.assert_not_called()
        sqlite_connect.assert_not_called()


_CONECTAR = sqlite3.connect


class _ConexaoObservada(sqlite3.Connection):
    interromper_saida = None
    falhar_rollback = False
    falhar_fechamento = False
    commits = 0
    reversoes = 0
    insercoes = 0

    def cursor(self):
        return super().cursor(factory=_CursorObservado)

    def commit(self):
        self.commits += 1
        return super().commit()

    def rollback(self):
        self.reversoes += 1
        if self.falhar_rollback:
            raise sqlite3.OperationalError("rollback sintético")
        return super().rollback()

    def close(self):
        if self.falhar_fechamento:
            raise sqlite3.OperationalError("fechamento sintético")
        return super().close()


class _CursorObservado(sqlite3.Cursor):
    def execute(self, sql, parametros=()):
        conn = self.connection
        if conn.interromper_saida is not None and "INSERT INTO movimentacoes" in sql:
            conn.insercoes += 1
            if conn.insercoes == 2:
                raise conn.interromper_saida
        return super().execute(sql, parametros)


class TestCicloTransacaoMovimentacao(unittest.TestCase):
    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.banco = pasta / "movimentacoes-sinteticas.sqlite3"
        self.enterContext(patch.object(database, "get_db_path", return_value=str(self.banco)))
        self.enterContext(patch.object(database, "_load_env_file"))
        self.enterContext(patch.dict("os.environ", {"SEAGBH_DB_ENGINE": "sqlite"}))
        with patch.object(sqlite3, "connect", side_effect=self._conectar):
            self.db = database.Database()
        self.conn = self.db.conn
        self.addCleanup(self._limpar)

    @staticmethod
    def _conectar(*args, **kwargs):
        return _CONECTAR(*args, factory=_ConexaoObservada, **kwargs)

    def _limpar(self):
        self.conn.falhar_rollback = self.conn.falhar_fechamento = False
        self.db.fechar()

    def _equipamento(self, codigo):
        self.db.cadastrar_equipamento(codigo, codigo, "", "")
        return self.db.obter_id_por_codigo(codigo)

    def _evento(self, *itens):
        return self.db.criar_evento("Evento", "Local", "Equipe", "25/11/2026", "25/11/2026", itens)

    def _ler(self, sql):
        conn = _CONECTAR(self.banco)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def _registros(self):
        return (
            self._ler("SELECT id, status FROM eventos ORDER BY id"),
            self._ler("SELECT evento_id, equipamento_id, tipo FROM movimentacoes ORDER BY id"),
        )

    def _interromper_ultimo_retorno(self, evento, interrupcao):
        with patch.object(self.db, "_concluir_evento_validado", side_effect=interrupcao):
            with self.assertRaises(type(interrupcao)) as capturada:
                self.db.registrar_retorno(evento, "0001")
        self.assertIs(capturada.exception, interrupcao)

    def test_keyboardinterrupt_final_reverte_retorno_e_preserva_status_apos_fechar(self):
        item = self._equipamento("0001")
        evento = self._evento(item)
        commits = self.conn.commits
        self._interromper_ultimo_retorno(evento, KeyboardInterrupt("interrupção sintética"))
        self.db.fechar()
        self.assertEqual(self.conn.reversoes, 1)
        self.assertEqual(self.conn.commits, commits)
        self.assertEqual(self._registros(), ([(evento, "Agendado")], [(evento, item, "saida")]))

    def test_systemexit_reverte_evento_e_primeira_saida_apos_fechar_gui(self):
        primeiro = self._equipamento("0001")
        segundo = self._equipamento("0002")
        interrupcao = SystemExit(23)
        self.conn.interromper_saida = interrupcao
        commits = self.conn.commits
        with self.assertRaises(SystemExit) as capturada:
            self._evento(primeiro, segundo)
        self.assertIs(capturada.exception, interrupcao)
        self.db.fechar_para_gui()
        self.assertEqual(self.conn.insercoes, 2)
        self.assertEqual(self.conn.reversoes, 1)
        self.assertEqual(self.conn.commits, commits)
        self.assertEqual(self._registros(), ([], []))

    def test_excecao_comum_reverte_sem_inutilizar_conexao(self):
        item = self._equipamento("0001")
        evento = self._evento(item)
        self._interromper_ultimo_retorno(evento, RuntimeError("falha sintética"))
        self.assertEqual(self._registros(), ([(evento, "Agendado")], [(evento, item, "saida")]))
        self.assertTrue(self.db.registrar_retorno(evento, "0001").evento_concluido)
        self.assertEqual(self._registros(), (
            [(evento, "Concluído")], [(evento, item, "saida"), (evento, item, "retorno")],
        ))

    def test_rollback_falho_bloqueia_novas_escritas_e_fecha_sem_commit(self):
        item = self._equipamento("0001")
        evento = self._evento(item)
        interrupcao = KeyboardInterrupt("interrupção sintética")
        self.conn.falhar_rollback = True
        commits = self.conn.commits
        self._interromper_ultimo_retorno(evento, interrupcao)
        with self.assertRaises(RuntimeError):
            self.db.cadastrar_equipamento("0002", "Não grava", "", "")
        self.db.fechar_para_gui()
        self.assertEqual(self.conn.reversoes, 1)
        self.assertEqual(self.conn.commits, commits)
        self.assertEqual(self._registros(), ([(evento, "Agendado")], [(evento, item, "saida")]))
        self.assertEqual(self._ler("SELECT codigo_barras FROM equipamentos ORDER BY id"), [("0001",)])

    def test_fechamento_falho_e_visivel_e_pode_ser_repetido_sem_commit(self):
        item = self._equipamento("0001")
        evento = self._evento(item)
        commits = self.conn.commits
        self.conn.falhar_rollback = self.conn.falhar_fechamento = True
        self._interromper_ultimo_retorno(evento, KeyboardInterrupt("interrupção sintética"))
        with self.assertRaisesRegex(sqlite3.OperationalError, "fechamento sintético"):
            self.db.fechar_para_gui()
        self.conn.falhar_fechamento = False
        self.db.fechar_para_gui()
        self.assertEqual(self.conn.commits, commits)
        self.assertEqual(self._registros(), ([(evento, "Agendado")], [(evento, item, "saida")]))

    def test_fechamento_normal_nao_confirma_sql_pendente(self):
        self.db.cursor.execute(
            "INSERT INTO equipamentos (codigo_barras, nome, data_cadastro) VALUES (?, ?, ?)",
            ("0001", "Mesa", "25/11/2026"),
        )
        commits = self.conn.commits
        self.db.fechar()
        self.assertEqual(self.conn.commits, commits)
        self.assertEqual(self._ler("SELECT codigo_barras FROM equipamentos"), [])

class DiagnosticoEsquemaSQLiteTests(unittest.TestCase):
    """Sem abrir banco operacional: DDL real e variantes sintéticas."""

    def setUp(self):
        self.banco = Path(self.enterContext(tempfile.TemporaryDirectory())) / "diagnostico.db"
        from src.core import esquema_sqlite
        self.mod = esquema_sqlite

    def criar_atual(self):
        with patch.object(database, "_load_env_file"), \
             patch.object(database, "get_db_path", return_value=str(self.banco)), \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "sqlite"}, clear=True):
            db = database.Database()
        db.fechar()

    def escrever(self, sql):
        with closing(sqlite3.connect(self.banco)) as conn:
            conn.executescript(sql)

    def diagnosticar(self):
        with closing(sqlite3.connect(self.banco.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            antes = conn.execute("SELECT type, name, sql FROM main.sqlite_schema ORDER BY name").fetchall()
            estado = self.mod.diagnosticar_esquema(conn)
            self.assertTrue(conn.in_transaction)
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone(), (1,))
            self.assertEqual(conn.execute("PRAGMA trusted_schema").fetchone(), (0,))
            self.assertEqual(conn.execute("SELECT type, name, sql FROM main.sqlite_schema ORDER BY name").fetchall(), antes)
            self.assertEqual(conn.total_changes, 0)
            self.assertFalse(estado.compatibilidade_comprovada)
            conn.rollback()
            return estado

    def codigos(self, resultado):
        return {a.codigo for a in resultado.achados}

    def test_esquema_vazio_e_atual(self):
        self.escrever("")
        vazio = self.diagnosticar()
        self.assertEqual(vazio.estado, self.mod.EstadoEsquema.VAZIO)
        self.assertEqual(vazio.achados, ())
        self.criar_atual()
        atual = self.diagnosticar()
        self.assertEqual(atual.estado, self.mod.EstadoEsquema.ESTRUTURA_RECONHECIDA)
        self.assertEqual(atual.achados, ())
        self.assertEqual(atual.versao_contrato, 1)

    def test_esquema_legado_somente_colunas_migraveis(self):
        self.criar_atual()
        self.escrever("ALTER TABLE eventos DROP COLUMN local_evento; ALTER TABLE eventos DROP COLUMN notas;")
        resultado = self.diagnosticar()
        self.assertEqual(resultado.estado, self.mod.EstadoEsquema.LEGADO_MIGRAVEL)
        self.assertEqual(resultado.migracoes_conhecidas, ("local_evento", "notas"))
        self.assertEqual(resultado.achados, ())

    def test_versao_desconhecida_e_objeto_extra_nao_autorizam(self):
        self.criar_atual()
        self.escrever("PRAGMA user_version=99; PRAGMA application_id=123; CREATE TABLE extra_privado(id);")
        resultado = self.diagnosticar()
        self.assertEqual(resultado.estado, self.mod.EstadoEsquema.NAO_COMPROVADO)
        self.assertEqual(self.codigos(resultado), {
            "user_version_nao_reconhecida", "application_id_nao_reconhecido",
            "objeto_extra_nao_avaliado"})
        self.assertNotIn("extra_privado", repr(resultado))

    def test_orfao_sem_fk_e_tipo_nulo_detectados_independentemente(self):
        self.criar_atual()
        self.escrever("""
            DROP TABLE movimentacoes;
            CREATE TABLE movimentacoes(
              id INTEGER PRIMARY KEY, evento_id INTEGER NOT NULL,
              equipamento_id INTEGER NOT NULL, data_movimentacao TEXT NOT NULL,
              tipo TEXT CHECK(tipo IN ('saida','retorno')));
            INSERT INTO movimentacoes VALUES (1, 88, 99, 'sintetico', NULL);
        """)
        with closing(sqlite3.connect(self.banco)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        resultado = self.diagnosticar()
        self.assertEqual(resultado.estado, self.mod.EstadoEsquema.INCOMPATIVEL)
        self.assertIn("chaves_estrangeiras_incompativeis", self.codigos(resultado))
        self.assertIn("tipo_movimentacao_invalido", self.codigos(resultado))
        self.assertEqual({a.coluna for a in resultado.achados if a.codigo == "referencia_logica_invalida"},
                         {"evento_id", "equipamento_id"})
        self.assertNotIn("sintetico", repr(resultado))

    def test_unique_parcial_nao_substitui_restricao(self):
        self.criar_atual()
        self.escrever("""
            DROP TABLE equipamentos;
            CREATE TABLE equipamentos(id INTEGER PRIMARY KEY, codigo_barras TEXT NOT NULL,
              nome TEXT NOT NULL, descricao TEXT, localizacao TEXT, data_cadastro TEXT NOT NULL);
            CREATE UNIQUE INDEX parcial ON equipamentos(codigo_barras) WHERE nome='A';
        """)
        self.assertIn("codigo_barras_sem_unique_esperado", self.codigos(self.diagnosticar()))

    def test_view_nao_e_tabela_e_nao_e_consultada(self):
        self.criar_atual()
        self.escrever("DROP TABLE auditoria; CREATE VIEW auditoria AS SELECT * FROM inexistente;")
        resultado = self.diagnosticar()
        self.assertEqual(resultado.estado, self.mod.EstadoEsquema.INCOMPATIVEL)
        self.assertIn("tipo_tabela_incompativel", self.codigos(resultado))

    def test_coluna_tipo_nulabilidade_e_pk_incompativeis(self):
        self.criar_atual()
        self.escrever("""
            DROP TABLE auditoria;
            CREATE TABLE auditoria(id TEXT, tabela TEXT, item_id INTEGER NOT NULL,
                acao TEXT NOT NULL, detalhes TEXT, data TEXT NOT NULL, usuario TEXT);
        """)
        self.assertTrue({"tipo_declarado_incompativel", "nulabilidade_incompativel",
                         "chave_primaria_incompativel"} <= self.codigos(self.diagnosticar()))

    def test_coluna_gerada_e_trigger_nao_avaliados(self):
        self.criar_atual()
        self.escrever("""
            ALTER TABLE equipamentos ADD COLUMN derivado TEXT GENERATED ALWAYS AS (nome) VIRTUAL;
            CREATE TRIGGER tr_sintetico AFTER INSERT ON eventos BEGIN SELECT 1; END;
        """)
        resultado = self.diagnosticar()
        self.assertTrue({"coluna_oculta_ou_gerada", "trigger_nao_avaliado"} <= self.codigos(resultado))
        self.assertNotIn("tr_sintetico", repr(resultado))

    def test_exige_transacao_e_configuracao_preserva_row_factory(self):
        self.criar_atual()
        with closing(sqlite3.connect(self.banco)) as conn:
            with self.assertRaisesRegex(self.mod.ErroDiagnosticoEsquema, "transacao_leitura_necessaria"):
                self.mod.diagnosticar_esquema(conn)
            conn.execute("BEGIN")
            with self.assertRaisesRegex(self.mod.ErroDiagnosticoEsquema, "configuracao_leitura_necessaria"):
                self.mod.diagnosticar_esquema(conn)
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.row_factory = sqlite3.Row
            self.assertEqual(self.mod.diagnosticar_esquema(conn).estado,
                             self.mod.EstadoEsquema.ESTRUTURA_RECONHECIDA)
            self.assertIs(conn.row_factory, sqlite3.Row)
            self.assertTrue(conn.in_transaction)

    def test_snapshot_nao_confunde_commit_concorrente(self):
        self.criar_atual()
        with closing(sqlite3.connect(self.banco)) as leitor:
            leitor.execute("PRAGMA query_only=ON")
            leitor.execute("PRAGMA trusted_schema=OFF")
            leitor.execute("BEGIN")
            leitor.execute("SELECT count(*) FROM main.sqlite_schema").fetchone()
            self.escrever("PRAGMA user_version=99;")
            self.assertEqual(self.mod.diagnosticar_esquema(leitor).estado,
                             self.mod.EstadoEsquema.ESTRUTURA_RECONHECIDA)
            leitor.rollback()
        self.assertEqual(self.diagnosticar().estado, self.mod.EstadoEsquema.NAO_COMPROVADO)

    def test_falha_sqlite_nao_vira_resultado_limpo(self):
        self.criar_atual()
        with closing(sqlite3.connect(self.banco)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            conn.set_authorizer(lambda *_: sqlite3.SQLITE_DENY)
            with self.assertRaisesRegex(self.mod.ErroDiagnosticoEsquema, "consulta_sqlite_falhou"):
                self.mod.diagnosticar_esquema(conn)
            self.assertTrue(conn.in_transaction)

class BootstrapEsquemaSQLiteLabTests(unittest.TestCase):
    def setUp(self):
        from src.core import bootstrap_sqlite_lab as lab
        self.lab = lab
        self.banco = Path(self.enterContext(tempfile.TemporaryDirectory())) / "bootstrap-lab.db"
        self.conn = self.enterContext(closing(sqlite3.connect(self.banco)))
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA trusted_schema=OFF")

    def assinatura(self, conn=None):
        return (conn or self.conn).execute(
            "SELECT type,name,tbl_name,sql FROM main.sqlite_schema ORDER BY type,name").fetchall()

    def versao(self):
        return self.conn.execute("PRAGMA user_version").fetchone()[0]

    def inicializar(self):
        resultado = self.lab.inicializar_esquema_lab(self.conn)
        self.assertFalse(self.conn.in_transaction)
        return resultado

    def criar_referencia(self, ausentes=()):
        for ddl in self.lab._ddl_referencia(ausentes):
            self.conn.execute(ddl)

    def test_novo_versionado_idempotente_e_paridade_database(self):
        novo = self.inicializar()
        self.assertTrue(novo.criado)
        self.assertEqual((novo.versao_anterior, novo.versao), (0, 1))
        antes = self.assinatura()
        outro = self.banco.with_name("database-atual.db")
        with patch.object(database, "_load_env_file"), \
             patch.object(database, "get_db_path", return_value=str(outro)), \
             patch.dict(os.environ, {"SEAGBH_DB_ENGINE": "sqlite"}, clear=True):
            db = database.Database()
        db.fechar()
        with closing(sqlite3.connect(outro)) as atual:
            self.assertEqual(self.assinatura(atual), antes)
        repetido = self.inicializar()
        self.assertFalse(repetido.criado)
        self.assertEqual((repetido.versao_anterior, repetido.versao), (1, 1))
        self.assertEqual(self.assinatura(), antes)

    def test_legado_migra_preserva_dados_e_sequencia(self):
        self.criar_referencia(("local_evento", "notas"))
        self.conn.execute("INSERT INTO eventos(id,nome_evento,responsavel,data_inicio,data_fim) "
                          "VALUES(40,'Legado','Equipe','01/01/2000','02/01/2000')")
        self.conn.commit()
        self.assertEqual(self.inicializar().colunas_adicionadas, ("local_evento", "notas"))
        self.assertEqual(self.conn.execute("SELECT id,nome_evento,local_evento,notas FROM eventos").fetchall(),
                         [(40, "Legado", "Não especificado", "")])
        self.assertEqual(self.conn.execute("SELECT seq FROM sqlite_sequence WHERE name='eventos'").fetchall(), [(40,)])
        self.assertEqual(self.inicializar().colunas_adicionadas, ())
        self.conn.execute("INSERT INTO eventos(nome_evento,responsavel,data_inicio,data_fim) "
                          "VALUES('Novo','Equipe','01/01/2000','02/01/2000')")
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT max(id) FROM eventos").fetchone(), (41,))

    def test_legado_parcial_preserva_coluna_existente(self):
        self.criar_referencia(("notas",))
        self.conn.execute("INSERT INTO eventos(nome_evento,local_evento,responsavel,data_inicio,data_fim) "
                          "VALUES('Legado','Sala original','Equipe','01/01/2000','02/01/2000')")
        self.conn.commit()
        self.assertEqual(self.inicializar().colunas_adicionadas, ("notas",))
        self.assertEqual(self.conn.execute("SELECT local_evento,notas FROM eventos").fetchall(),
                         [("Sala original", "")])

    def test_falha_ddl_versao_e_commit_revertem_bootstrap_inteiro(self):
        for fase in ("ddl", "versao", "commit"):
            with self.subTest(fase=fase):
                def negar(acao, arg1, arg2, *_):
                    if fase == "ddl" and acao == sqlite3.SQLITE_CREATE_TABLE and arg1 == "manutencao":
                        return sqlite3.SQLITE_DENY
                    if fase == "versao" and acao == sqlite3.SQLITE_PRAGMA and arg1 == "user_version" and arg2 is not None:
                        return sqlite3.SQLITE_DENY
                    if fase == "commit" and acao == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                self.conn.set_authorizer(negar)
                try:
                    with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "operacao_sqlite_falhou"):
                        self.inicializar()
                finally:
                    self.conn.set_authorizer(None)
                self.assertFalse(self.conn.in_transaction)
                self.assertEqual(self.assinatura(), [])
                self.assertEqual(self.versao(), 0)
        self.assertTrue(self.inicializar().criado)

    def test_falha_segundo_alter_reverte_primeiro(self):
        self.criar_referencia(("local_evento", "notas"))
        antes = self.assinatura()
        alters = []
        def negar(acao, *_):
            if acao == sqlite3.SQLITE_ALTER_TABLE:
                alters.append(acao)
                if len(alters) == 2:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.conn.set_authorizer(negar)
        try:
            with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "operacao_sqlite_falhou"):
                self.inicializar()
        finally:
            self.conn.set_authorizer(None)
        self.assertEqual(len(alters), 2)
        self.assertEqual(self.assinatura(), antes)
        self.assertEqual(self.versao(), 0)
        self.assertEqual(self.inicializar().colunas_adicionadas, ("local_evento", "notas"))

    def test_ddl_extra_ou_check_diferente_nao_e_aceito(self):
        self.criar_referencia()
        self.conn.execute("CREATE INDEX extra ON eventos(nome_evento)")
        antes = self.assinatura()
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "ddl_nao_reconhecido"):
            self.inicializar()
        self.assertEqual(self.assinatura(), antes)
        self.conn.execute("DROP INDEX extra")
        self.conn.execute("DROP TABLE movimentacoes")
        ddl = next(d for d in self.lab._DDL if d.startswith("CREATE TABLE IF NOT EXISTS movimentacoes "))
        self.conn.execute(ddl.replace("CHECK(tipo IN ('saida', 'retorno'))", ""))
        antes = self.assinatura()
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "ddl_nao_reconhecido"):
            self.inicializar()
        self.assertEqual(self.assinatura(), antes)
        self.assertEqual(self.versao(), 0)

    def test_versao_desconhecida_e_marcador_sem_estrutura(self):
        for versao, codigo in ((99, "versao_desconhecida"), (1, "versao_sem_estrutura_correspondente")):
            self.conn.execute(f"PRAGMA user_version={versao}")
            with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, codigo):
                self.inicializar()
            self.assertEqual(self.versao(), versao)
            self.assertEqual(self.assinatura(), [])
        self.conn.execute("PRAGMA user_version=0")
        self.conn.execute("PRAGMA application_id=123")
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "application_id_desconhecido"):
            self.inicializar()

    def test_dados_invalidos_impedem_migracao_e_versao(self):
        self.criar_referencia(("local_evento", "notas"))
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute("INSERT INTO movimentacoes(evento_id,equipamento_id,data_movimentacao,tipo) "
                          "VALUES(88,99,'sintetico',NULL)")
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys=ON")
        antes = self.assinatura()
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "diagnostico_incompativel"):
            self.inicializar()
        self.assertEqual(self.assinatura(), antes)
        self.assertEqual(self.versao(), 0)
        self.assertEqual(self.conn.execute("SELECT evento_id,equipamento_id,tipo FROM movimentacoes").fetchall(),
                         [(88,99,None)])

    def test_transacao_do_chamador_nao_e_encerrada(self):
        self.conn.execute("BEGIN")
        self.conn.execute("CREATE TABLE pendente(id INTEGER)")
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "conexao_ociosa_necessaria"):
            self.inicializar()
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual(self.assinatura(), [])

    def test_configuracao_e_objetos_temporarios_recusados(self):
        self.conn.execute("PRAGMA trusted_schema=ON")
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "configuracao_lab_necessaria"):
            self.inicializar()
        self.conn.execute("PRAGMA trusted_schema=OFF")
        self.conn.execute("CREATE TEMP TABLE eventos(id INTEGER)")
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "objetos_temporarios_nao_suportados"):
            self.inicializar()
        self.conn.execute("DROP TABLE temp.eventos")
        self.conn.execute("ATTACH DATABASE ':memory:' AS outro")
        with self.assertRaisesRegex(self.lab.ErroBootstrapSQLite, "banco_anexado_nao_suportado"):
            self.inicializar()
        self.conn.execute("DETACH DATABASE outro")
        self.assertTrue(self.inicializar().criado)

    def test_duas_inicializacoes_concorrentes(self):
        from concurrent.futures import ThreadPoolExecutor
        barreira = threading.Barrier(2, timeout=10)
        def inicializar():
            with closing(sqlite3.connect(self.banco, timeout=30)) as conn:
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA trusted_schema=OFF")
                barreira.wait()
                return self.lab.inicializar_esquema_lab(conn)
        with ThreadPoolExecutor(max_workers=2) as pool:
            tarefas = [pool.submit(inicializar) for _ in range(2)]
            resultados = [t.result(timeout=45) for t in tarefas]
        self.assertEqual(sorted(r.versao_anterior for r in resultados), [0,1])
        self.assertEqual(sum(r.criado for r in resultados), 1)
        self.assertEqual(self.versao(), 1)

