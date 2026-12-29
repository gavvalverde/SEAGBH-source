"""Bootstrap versionado EXCLUSIVO de laboratório, sem chamador operacional."""
from contextlib import closing
from dataclasses import dataclass
import sqlite3

from .esquema_sqlite import EstadoEsquema, _diagnosticar

VERSAO_ESQUEMA_LAB = 1


class ErroBootstrapSQLite(RuntimeError):
    """Código de falha sem SQL, caminho ou conteúdo de registros."""


@dataclass(frozen=True, slots=True)
class ResultadoBootstrapSQLite:
    versao_anterior: int
    versao: int
    criado: bool
    colunas_adicionadas: tuple[str, ...]


# DDL SQLite corrente copiado literalmente; paridade testada com Database.
_DDL = (
    """CREATE TABLE IF NOT EXISTS equipamentos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    codigo_barras TEXT UNIQUE NOT NULL,
                    nome TEXT NOT NULL,
                    descricao TEXT,
                    localizacao TEXT,
                    data_cadastro TEXT NOT NULL
                )""",
    """CREATE TABLE IF NOT EXISTS eventos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nome_evento TEXT NOT NULL,
                    local_evento TEXT NOT NULL DEFAULT 'Não especificado',
                    responsavel TEXT NOT NULL,
                    data_inicio TEXT NOT NULL,
                    data_fim TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Agendado',
                    notas TEXT DEFAULT ''
                )""",
    """CREATE TABLE IF NOT EXISTS movimentacoes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    evento_id INTEGER NOT NULL,
                    equipamento_id INTEGER NOT NULL,
                    data_movimentacao TEXT NOT NULL,
                    tipo TEXT CHECK(tipo IN ('saida', 'retorno')),
                    FOREIGN KEY(evento_id) REFERENCES eventos(id) ON DELETE CASCADE,
                    FOREIGN KEY(equipamento_id) REFERENCES equipamentos(id) ON DELETE CASCADE
                )""",
    """CREATE TABLE IF NOT EXISTS manutencao (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    equipamento_id INTEGER NOT NULL,
                    data_saida TEXT NOT NULL,
                    local_manutencao TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Em manutenção',
                    FOREIGN KEY(equipamento_id) REFERENCES equipamentos(id)
                )""",
    """CREATE TABLE IF NOT EXISTS auditoria (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tabela TEXT NOT NULL,
                    item_id INTEGER NOT NULL,
                    acao TEXT NOT NULL,
                    detalhes TEXT,
                    data TEXT NOT NULL,
                    usuario TEXT DEFAULT 'Sistema'
                )""",
)
_MIGRACOES = (
    ("local_evento", "ALTER TABLE main.eventos ADD COLUMN local_evento TEXT NOT NULL DEFAULT 'Não especificado'"),
    ("notas", "ALTER TABLE main.eventos ADD COLUMN notas TEXT DEFAULT ''"),
)


def _ler(conn, sql, parametros=()):
    with closing(conn.cursor()) as cursor:
        cursor.row_factory = None
        cursor.execute(sql, parametros)
        return cursor.fetchall()


def _executar(conn, sql):
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql)


def _assinatura(conn):
    return tuple(_ler(conn, "SELECT type,name,tbl_name,sql FROM main.sqlite_schema ORDER BY type,name"))


def _ddl_referencia(ausentes):
    for ddl in _DDL:
        if ddl.startswith("CREATE TABLE IF NOT EXISTS eventos "):
            for coluna, comando in _MIGRACOES:
                if coluna in ausentes:
                    definicao = comando.split("ADD COLUMN ", 1)[1]
                    trecho = ("                    " + definicao + ",\n" if coluna == "local_evento"
                              else ",\n                    " + definicao)
                    if ddl.count(trecho) != 1:
                        raise ErroBootstrapSQLite("referencia_ddl_inconsistente")
                    ddl = ddl.replace(trecho, "", 1)
        yield ddl


def _referencias():
    """Gera assinaturas de DDL confiável em memória, nunca SQL do alvo."""
    completas, legadas = set(), {}
    for ausentes in ((), ("local_evento",), ("notas",), ("local_evento", "notas")):
        with closing(sqlite3.connect(":memory:")) as ref:
            for ddl in _ddl_referencia(ausentes):
                _executar(ref, ddl)
            if ausentes:
                legadas[_assinatura(ref)] = ausentes
                for coluna, comando in _MIGRACOES:
                    if coluna in ausentes:
                        _executar(ref, comando)
            completas.add(_assinatura(ref))
    return completas, legadas


def inicializar_esquema_lab(conn: sqlite3.Connection) -> ResultadoBootstrapSQLite:
    """Inspeção, DDL, validação e versão em uma transação de escrita.

    Somente fixtures descartáveis. Conexão emprestada, exclusiva do chamador,
    ociosa e configurada previamente. Não abre arquivo, não altera PRAGMAs de
    conexão nem integra Database. Chamador limita prazo, controla fechamento
    e descarta conexão se rollback falhar. Não é sandbox para conexão hostil.
    """
    if not isinstance(conn, sqlite3.Connection) or conn.in_transaction:
        raise ErroBootstrapSQLite("conexao_ociosa_necessaria")
    if conn.text_factory is not str:
        raise ErroBootstrapSQLite("text_factory_nao_suportada")
    try:
        for pragma, esperado in (("foreign_keys", 1), ("trusted_schema", 0),
                                 ("query_only", 0), ("ignore_check_constraints", 0)):
            if _ler(conn, "PRAGMA " + pragma) != [(esperado,)]:
                raise ErroBootstrapSQLite("configuracao_lab_necessaria")
        if _ler(conn, "PRAGMA main.journal_mode") not in [[(m,)] for m in
                                                       ("delete", "truncate", "persist", "wal")]:
            raise ErroBootstrapSQLite("journal_nao_suportado")
        if any(r[1] not in ("main", "temp") for r in _ler(conn, "PRAGMA database_list")):
            raise ErroBootstrapSQLite("banco_anexado_nao_suportado")
        if _ler(conn, "SELECT 1 FROM temp.sqlite_schema LIMIT 1"):
            raise ErroBootstrapSQLite("objetos_temporarios_nao_suportados")
        completas, legadas = _referencias()
        _executar(conn, "BEGIN IMMEDIATE")
        versao = _ler(conn, "PRAGMA main.user_version")[0][0]
        if versao not in (0, VERSAO_ESQUEMA_LAB):
            raise ErroBootstrapSQLite("versao_desconhecida")
        if _ler(conn, "PRAGMA main.application_id") != [(0,)]:
            raise ErroBootstrapSQLite("application_id_desconhecido")
        assinatura = _assinatura(conn)
        criado = not assinatura
        ausentes = legadas.get(assinatura, ())
        if versao == VERSAO_ESQUEMA_LAB and assinatura not in completas:
            raise ErroBootstrapSQLite("versao_sem_estrutura_correspondente")
        if criado:
            for ddl in _DDL:
                _executar(conn, ddl)
        elif assinatura in legadas:
            for coluna, comando in _MIGRACOES:
                if coluna in ausentes:
                    _executar(conn, comando)
        elif assinatura not in completas:
            raise ErroBootstrapSQLite("ddl_nao_reconhecido")
        if _assinatura(conn) not in completas:
            raise ErroBootstrapSQLite("ddl_final_nao_reconhecido")
        diag = _diagnosticar(lambda sql, params=(): _ler(conn, sql, params),
                             versoes_reconhecidas=(0, VERSAO_ESQUEMA_LAB))
        if diag.estado is not EstadoEsquema.ESTRUTURA_RECONHECIDA:
            raise ErroBootstrapSQLite("diagnostico_incompativel")
        if _ler(conn, "PRAGMA main.integrity_check(1)") != [("ok",)]:
            raise ErroBootstrapSQLite("integridade_invalida")
        if _ler(conn, "SELECT EXISTS(SELECT 1 FROM pragma_foreign_key_check(NULL, 'main'))") != [(0,)]:
            raise ErroBootstrapSQLite("referencias_invalidas")
        if versao == 0:
            _executar(conn, "PRAGMA main.user_version=1")
        if _ler(conn, "PRAGMA main.user_version") != [(VERSAO_ESQUEMA_LAB,)]:
            raise ErroBootstrapSQLite("versao_nao_confirmada")
        _executar(conn, "COMMIT")
        return ResultadoBootstrapSQLite(versao, VERSAO_ESQUEMA_LAB, criado, ausentes)
    except BaseException as erro:
        try:
            if conn.in_transaction:
                _executar(conn, "ROLLBACK")
        except BaseException:
            raise ErroBootstrapSQLite("rollback_falhou_descartar_conexao") from None
        if isinstance(erro, sqlite3.Error):
            raise ErroBootstrapSQLite("operacao_sqlite_falhou") from None
        raise
