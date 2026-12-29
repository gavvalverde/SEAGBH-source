"""Carga SQLite → PostgreSQL direto, somente para homologação autorizada.

Não é sincronizador Supabase nem ferramenta de substituição de dados existentes.
Exige destino explícito e schema novo; consulte MIGRACAO_POSTGRES.md.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import re
import sys
from typing import Iterable

# Invocação direta pela raiz, sem importar Database ou iniciar a aplicação.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.conexao_sqlite_protegida import abrir_conexao_operacional


TABLES = [
    (
        "equipamentos",
        ["id", "codigo_barras", "nome", "descricao", "localizacao", "data_cadastro"],
    ),
    (
        "eventos",
        [
            "id",
            "nome_evento",
            "local_evento",
            "responsavel",
            "data_inicio",
            "data_fim",
            "status",
            "notas",
        ],
    ),
    (
        "movimentacoes",
        ["id", "evento_id", "equipamento_id", "data_movimentacao", "tipo"],
    ),
    (
        "manutencao",
        ["id", "equipamento_id", "data_saida", "local_manutencao", "status"],
    ),
    (
        "auditoria",
        ["id", "tabela", "item_id", "acao", "detalhes", "data", "usuario"],
    ),
]


_LIMITE_SERIAL = 2_147_483_647
_NOME = re.compile(r"[a-z_][a-z0-9_]{0,62}", re.ASCII)
_SCHEMA = re.compile(r"equipalvo_migracao_[a-z0-9_]{1,40}", re.ASCII)
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", re.ASCII)


class ErroMigracao(RuntimeError):
    """Código de falha sem credenciais, caminhos, SQL ou dados de registros."""


def _validar_destino(args: argparse.Namespace, senha: str) -> str:
    if os.getenv("PGHOSTADDR") or os.getenv("PGSERVICE"):
        raise ErroMigracao("configuracao_libpq_implicita")
    if getattr(args, "truncate", False) is not False:
        raise ErroMigracao("truncate_nao_permitido")
    if getattr(args, "confirmar_homologacao", False) is not True:
        raise ErroMigracao("homologacao_nao_confirmada")
    for valor, regra in ((args.pg_db, _NOME), (args.pg_user, _NOME),
                         (args.pg_host, _HOST), (args.pg_schema, _SCHEMA)):
        if type(valor) is not str or regra.fullmatch(valor) is None:
            raise ErroMigracao("identidade_destino_invalida")
    if type(args.pg_port) is not int or not 1 <= args.pg_port <= 65535:
        raise ErroMigracao("porta_destino_invalida")
    if type(senha) is not str or not senha or "\x00" in senha:
        raise ErroMigracao("credencial_destino_ausente")
    # Único identificador escolhido pelo operador, validado antes de interpolar.
    return '"' + args.pg_schema + '"'


def _confirmar_identidade(pg_cur, args):
    pg_cur.execute("SET LOCAL search_path = pg_catalog")
    pg_cur.execute("SET LOCAL lock_timeout = '5s'")
    pg_cur.execute("SET LOCAL statement_timeout = '60s'")
    pg_cur.execute("SELECT current_database(), current_user, session_user, "
                   "current_setting('transaction_read_only')")
    if pg_cur.fetchone() != (args.pg_db, args.pg_user, args.pg_user, "off"):
        raise ErroMigracao("identidade_destino_divergente")


def _ensure_schema(pg_cur, schema: str) -> None:
    # Sem IF NOT EXISTS: uma tentativa anterior ou destino existente impede
    # qualquer carga. Não há reaproveitamento, DROP, DELETE ou TRUNCATE.
    pg_cur.execute(f"CREATE SCHEMA {schema}")
    ddl = f"""
    CREATE TABLE {schema}.equipamentos (
        id SERIAL PRIMARY KEY,
        codigo_barras TEXT UNIQUE NOT NULL,
        nome TEXT NOT NULL,
        descricao TEXT,
        localizacao TEXT,
        data_cadastro TEXT NOT NULL
    );

    CREATE TABLE {schema}.eventos (
        id SERIAL PRIMARY KEY,
        nome_evento TEXT NOT NULL,
        local_evento TEXT NOT NULL DEFAULT 'Não especificado',
        responsavel TEXT NOT NULL,
        data_inicio TEXT NOT NULL,
        data_fim TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Agendado',
        notas TEXT DEFAULT ''
    );

    CREATE TABLE {schema}.movimentacoes (
        id SERIAL PRIMARY KEY,
        evento_id INTEGER NOT NULL REFERENCES {schema}.eventos(id) ON DELETE CASCADE,
        equipamento_id INTEGER NOT NULL REFERENCES {schema}.equipamentos(id) ON DELETE CASCADE,
        data_movimentacao TEXT NOT NULL,
        tipo TEXT CHECK(tipo IN ('saida', 'retorno'))
    );

    CREATE TABLE {schema}.manutencao (
        id SERIAL PRIMARY KEY,
        equipamento_id INTEGER NOT NULL REFERENCES {schema}.equipamentos(id),
        data_saida TEXT NOT NULL,
        local_manutencao TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Em manutenção'
    );

    CREATE TABLE {schema}.auditoria (
        id SERIAL PRIMARY KEY,
        tabela TEXT NOT NULL,
        item_id INTEGER NOT NULL,
        acao TEXT NOT NULL,
        detalhes TEXT,
        data TEXT NOT NULL,
        usuario TEXT DEFAULT 'Sistema'
    );
    """

    for stmt in [s.strip() for s in ddl.split(";") if s.strip()]:
        pg_cur.execute(stmt)


def _rows_from_sqlite(origem, table: str, columns: list[str]) -> list[tuple]:
    # Identificadores vêm exclusivamente de TABLES; não de argumentos da CLI.
    cols = ", ".join(columns)
    return origem.executar(f"SELECT {cols} FROM main.{table} ORDER BY id")


def _insert_rows(pg_cur, schema: str, table: str, columns: list[str], rows: Iterable[tuple]) -> int:
    rows = list(rows)
    if not rows:
        return 0

    cols = ", ".join(columns)
    placeholders = ", ".join(["%s"] * len(columns))
    sql = f"INSERT INTO {schema}.{table} ({cols}) VALUES ({placeholders})"
    pg_cur.executemany(sql, rows)
    return len(rows)


def _marcas_origem(origem) -> dict[str, int]:
    # AUTOINCREMENT conserva IDs já usados, mesmo após apagar o último registro.
    # A tabela interna é lida dentro do mesmo snapshot das cinco tabelas.
    nomes = {table for table, _ in TABLES}
    marcadores = {}
    for nome, valor in origem.executar("SELECT name, seq FROM main.sqlite_sequence"):
        if nome not in nomes:
            continue
        if (nome in marcadores or type(valor) is not int
                or not 0 <= valor < _LIMITE_SERIAL):
            raise ErroMigracao("sequencia_origem_invalida")
        marcadores[nome] = valor
    return marcadores


def _proximo_id(rows: list[tuple], marca: int) -> int:
    maior = marca
    for row in rows:
        if type(row[0]) is not int or not 1 <= row[0] < _LIMITE_SERIAL:
            raise ErroMigracao("id_fora_do_intervalo_serial")
        maior = max(maior, row[0])
    return maior + 1


def _reset_sequence(pg_cur, schema: str, table: str, proximo: int) -> None:
    # SERIAL cria esta sequência no schema novo, com nome determinístico.
    # Identificadores vêm de TABLES/schema validado e inteiro verificado;
    # parâmetros de valor de ALTER SEQUENCE não são suportados como DML.
    if type(proximo) is not int or not 1 <= proximo <= _LIMITE_SERIAL:
        raise ErroMigracao("sequencia_destino_invalida")
    pg_cur.execute(f"ALTER SEQUENCE {schema}.{table}_id_seq RESTART WITH {proximo}")


class _ParserMigracao(argparse.ArgumentParser):
    def error(self, message):
        # argparse pode reproduzir argumentos desconhecidos, inclusive uma
        # senha passada por engano no antigo --pg-password.
        super().error("argumentos inválidos ou incompletos; consulte --help.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = _ParserMigracao(description="Carga de homologação SQLite -> PostgreSQL",
                             allow_abbrev=False)
    parser.add_argument("--sqlite-path", required=True)
    parser.add_argument("--pg-host", required=True)
    parser.add_argument("--pg-port", type=int, required=True)
    parser.add_argument("--pg-db", required=True)
    parser.add_argument("--pg-user", required=True)
    parser.add_argument("--pg-schema", required=True,
                        help="Schema novo com prefixo equipalvo_migracao_")
    parser.add_argument("--confirmar-homologacao", action="store_true", required=True)
    # Reconhece o argumento histórico exclusivamente para recusá-lo com clareza.
    parser.add_argument("--truncate", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.truncate:
        parser.exit(2, "Migração recusada: --truncate não é permitido.\n")
    return args


def migrar(args: argparse.Namespace, *, conectar_postgres, senha_postgres: str) -> int:
    """Uma carga em schema novo, sem autorização de uso operacional.

    O operador fornece ambiente de homologação confiável, CA e credencial.
    A conferência lógica não comprova identidade física ou ausência de triggers
    de evento no servidor; nenhuma conexão real foi homologada por este código.
    """
    schema = _validar_destino(args, senha_postgres)
    caminho = Path(args.sqlite_path)
    if not caminho.is_absolute():
        caminho = Path.cwd() / caminho
    with ExitStack() as recursos:
        origem = abrir_conexao_operacional(banco=caminho, somente_leitura=True)
        recursos.callback(origem.fechar)
        origem.executar("SELECT name FROM main.sqlite_schema")
        for table, columns in TABLES:
            cols = ", ".join(columns)
            origem.executar(f"SELECT {cols} FROM main.{table} LIMIT 0")
        marcas = _marcas_origem(origem)

        pg_conn = conectar_postgres(
            host=args.pg_host,
            port=args.pg_port,
            dbname=args.pg_db,
            user=args.pg_user,
            password=senha_postgres,
            connect_timeout=10,
            sslmode="verify-full",
            gssencmode="disable",
            options="-c search_path=pg_catalog",
            target_session_attrs="read-write",
        )
        pendente = None
        try:
            try:
                if pg_conn.autocommit is not False:
                    raise ErroMigracao("transacao_destino_obrigatoria")
                with pg_conn.cursor() as pg_cur:
                    _confirmar_identidade(pg_cur, args)
                    _ensure_schema(pg_cur, schema)
                    total = 0
                    for table, columns in TABLES:
                        rows = _rows_from_sqlite(origem, table, columns)
                        proximo = _proximo_id(rows, marcas.get(table, 0))
                        inserted = _insert_rows(pg_cur, schema, table, columns, rows)
                        _reset_sequence(pg_cur, schema, table, proximo)
                        total += inserted
                        print(f"{table}: {inserted} registros preparados")
                # Inclui a confirmação de fechamento da origem no gate de commit.
                recursos.close()
            except BaseException:
                try:
                    pg_conn.rollback()
                except BaseException:
                    raise ErroMigracao("rollback_destino_nao_confirmado") from None
                raise
            try:
                pg_conn.commit()
            except BaseException:
                # O servidor pode ter confirmado antes da perda da resposta.
                # Não repetir, apagar o schema nem alegar rollback confirmado.
                raise ErroMigracao("commit_destino_indeterminado") from None
        except BaseException as erro:
            pendente = erro
            raise
        finally:
            try:
                pg_conn.close()
            except BaseException:
                if pendente is not None:
                    pendente.add_note("fechamento_destino_nao_confirmado")
                else:
                    raise ErroMigracao("commit_confirmado_fechamento_destino_pendente") from None
        return total


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # Não ler .env nem aceitar senha por argumentos/valores padrão.
    senha = os.getenv("SEAGBH_DB_PASSWORD", "")
    try:
        _validar_destino(args, senha)
    except ErroMigracao as erro:
        print(f"Migração recusada: {erro}", file=sys.stderr)
        return 2
    try:
        import psycopg  # type: ignore
    except ImportError:
        print("Dependência ausente: psycopg[binary].", file=sys.stderr)
        return 2
    try:
        total = migrar(args, conectar_postgres=psycopg.connect, senha_postgres=senha)
    except ErroMigracao as erro:
        print(f"Migração não concluída normalmente: {erro}", file=sys.stderr)
        return 1
    except Exception:
        # Exceções de driver podem conter SQL, credenciais, nomes ou registros.
        print("Migração falhou antes da confirmação normal; inspecione o destino autorizado.",
              file=sys.stderr)
        return 1
    print(f"Migração concluída. Total de registros inseridos: {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
