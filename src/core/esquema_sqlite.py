"""Contrato consultivo de esquema SQLite; não abre nem modifica bancos.

A conexão pertence ao chamador, deve estar em transação de leitura explícita,
query_only=ON e trusted_schema=OFF. O resultado descreve o snapshot, nunca
autoriza inicialização, migração, restauração ou reparo.
"""
from dataclasses import dataclass
from enum import Enum
import sqlite3


VERSAO_CONTRATO = 1  # Versão do diagnóstico, NÃO PRAGMA user_version.


class EstadoEsquema(str, Enum):
    VAZIO = "vazio"
    LEGADO_MIGRAVEL = "legado_migravel"
    ESTRUTURA_RECONHECIDA = "estrutura_reconhecida"
    INCOMPATIVEL = "incompativel"
    NAO_COMPROVADO = "nao_comprovado"


class ErroDiagnosticoEsquema(RuntimeError):
    """Código genérico, sem SQL, caminho, nomes desconhecidos ou dados."""


@dataclass(frozen=True, slots=True)
class AchadoEsquema:
    codigo: str
    tabela: str | None = None
    coluna: str | None = None


@dataclass(frozen=True, slots=True)
class DiagnosticoEsquema:
    estado: EstadoEsquema
    achados: tuple[AchadoEsquema, ...]
    migracoes_conhecidas: tuple[str, ...]
    versao_contrato: int = VERSAO_CONTRATO
    compatibilidade_comprovada: bool = False


# Tipos declarados e NOT NULL do DDL corrente; id é tratado separadamente.
_COLUNAS = {
    "equipamentos": {
        "id": ("INTEGER", False), "codigo_barras": ("TEXT", True),
        "nome": ("TEXT", True), "descricao": ("TEXT", False),
        "localizacao": ("TEXT", False), "data_cadastro": ("TEXT", True),
    },
    "eventos": {
        "id": ("INTEGER", False), "nome_evento": ("TEXT", True),
        "local_evento": ("TEXT", True), "responsavel": ("TEXT", True),
        "data_inicio": ("TEXT", True), "data_fim": ("TEXT", True),
        "status": ("TEXT", True), "notas": ("TEXT", False),
    },
    "movimentacoes": {
        "id": ("INTEGER", False), "evento_id": ("INTEGER", True),
        "equipamento_id": ("INTEGER", True), "data_movimentacao": ("TEXT", True),
        "tipo": ("TEXT", False),
    },
    "manutencao": {
        "id": ("INTEGER", False), "equipamento_id": ("INTEGER", True),
        "data_saida": ("TEXT", True), "local_manutencao": ("TEXT", True),
        "status": ("TEXT", True),
    },
    "auditoria": {
        "id": ("INTEGER", False), "tabela": ("TEXT", True),
        "item_id": ("INTEGER", True), "acao": ("TEXT", True),
        "detalhes": ("TEXT", False), "data": ("TEXT", True),
        "usuario": ("TEXT", False),
    },
}
_MIGRACOES = ("local_evento", "notas")
# (destino, origem, destino_coluna, on_update, on_delete, match)
_FKS = {
    "movimentacoes": {
        ("eventos", "evento_id", "id", "NO ACTION", "CASCADE", "NONE"),
        ("equipamentos", "equipamento_id", "id", "NO ACTION", "CASCADE", "NONE"),
    },
    "manutencao": {
        ("equipamentos", "equipamento_id", "id", "NO ACTION", "NO ACTION", "NONE"),
    },
}
_RELACOES = (
    ("movimentacoes", "evento_id", "eventos"),
    ("movimentacoes", "equipamento_id", "equipamentos"),
    ("manutencao", "equipamento_id", "equipamentos"),
)


def diagnosticar_esquema(conexao: sqlite3.Connection) -> DiagnosticoEsquema:
    """Inspeciona main em snapshot do chamador, sem commit, rollback ou DDL.

    Não altera PRAGMAs, progress handler ou row_factory. Requer conexão
    sqlite3 com resultados padrão de texto e tuplas. O chamador limita prazo
    e mantém o snapshot até consumir o resultado. Não é sandbox para SQLite
    hostil, nem diagnóstico físico ou validação completa de negócio.
    """
    if not isinstance(conexao, sqlite3.Connection) or not conexao.in_transaction:
        raise ErroDiagnosticoEsquema("transacao_leitura_necessaria")
    if conexao.text_factory is not str:
        raise ErroDiagnosticoEsquema("text_factory_nao_suportada")

    def ler(sql, parametros=()):
        cursor = conexao.cursor()
        try:
            cursor.row_factory = None
            cursor.execute(sql, parametros)
            return cursor.fetchall()
        finally:
            cursor.close()

    try:
        if (ler("PRAGMA query_only") != [(1,)] or
                ler("PRAGMA trusted_schema") != [(0,)]):
            raise ErroDiagnosticoEsquema("configuracao_leitura_necessaria")
        if any(row[1] not in ("main", "temp") for row in ler("PRAGMA database_list")):
            raise ErroDiagnosticoEsquema("banco_anexado_nao_suportado")
        return _diagnosticar(ler)
    except sqlite3.Error:
        raise ErroDiagnosticoEsquema("consulta_sqlite_falhou") from None


def _diagnosticar(ler, *, versoes_reconhecidas=(0,)) -> DiagnosticoEsquema:
    erros = []
    avisos = []
    migracoes = []
    aptas = set()

    def erro(codigo, tabela=None, coluna=None):
        erros.append(AchadoEsquema(codigo, tabela, coluna))

    def aviso(codigo, tabela=None):
        achado = AchadoEsquema(codigo, tabela)
        if achado not in avisos:
            avisos.append(achado)

    # Primeira leitura de main fixa o snapshot; nenhuma identificação é
    # inferida de nomes fornecidos pelo arquivo.
    objetos = ler("SELECT type, name, tbl_name FROM main.sqlite_schema")
    if ler("PRAGMA main.user_version") not in [[(v,)] for v in versoes_reconhecidas]:
        aviso("user_version_nao_reconhecida")
    if ler("PRAGMA main.application_id") != [(0,)]:
        aviso("application_id_nao_reconhecido")
    tabelas = {row[1]: row for row in ler("PRAGMA main.table_list")}
    for tipo, nome, dono in objetos:
        if tipo == "trigger":
            aviso("trigger_nao_avaliado", dono if dono in _COLUNAS else None)
        elif tipo in ("table", "view") and nome not in _COLUNAS and not nome.startswith("sqlite_"):
            aviso("objeto_extra_nao_avaliado")
    if not objetos and not avisos:
        return DiagnosticoEsquema(EstadoEsquema.VAZIO, (), ())
    # Não consultar dados de views, tabelas virtuais, shadow tables ou
    # tabelas com colunas ocultas/geradas.
    for tabela, esperado in _COLUNAS.items():
        info = tabelas.get(tabela)
        if info is None:
            erro("tabela_ausente", tabela)
            continue
        if info[2] != "table" or info[4] != 0:
            erro("tipo_tabela_incompativel", tabela)
            continue
        # Identificadores SQL abaixo pertencem exclusivamente às constantes.
        campos = {row[1]: row for row in ler(f'PRAGMA main.table_xinfo("{tabela}")')}
        if any(row[6] != 0 for row in campos.values()):
            erro("coluna_oculta_ou_gerada", tabela)
            continue
        if set(campos) - esperado.keys():
            aviso("colunas_extras_nao_avaliadas", tabela)
        estrutura_ok = True
        for coluna, (tipo, obrigatoria) in esperado.items():
            row = campos.get(coluna)
            if row is None:
                if tabela == "eventos" and coluna in _MIGRACOES:
                    migracoes.append(coluna)
                else:
                    erro("coluna_ausente", tabela, coluna)
                    estrutura_ok = False
                continue
            if row[2].strip().upper() != tipo:
                erro("tipo_declarado_incompativel", tabela, coluna)
                estrutura_ok = False
            if coluna != "id" and bool(row[3]) != obrigatoria:
                erro("nulabilidade_incompativel", tabela, coluna)
                estrutura_ok = False
        if [row[1] for row in campos.values() if row[5]] != ["id"]:
            erro("chave_primaria_incompativel", tabela, "id")
            estrutura_ok = False
        indices = ler(f'PRAGMA main.index_list("{tabela}")')
        if any(row[3] == "pk" for row in indices):
            erro("chave_primaria_nao_rowid", tabela, "id")
            estrutura_ok = False
        if tabela == "equipamentos":
            unico = False
            for _, nome, unique, _, parcial in indices:
                if not unique or parcial:
                    continue
                # Nome do índice vem do banco e é parâmetro, nunca SQL.
                chaves = [(row[2], row[4]) for row in ler(
                    "SELECT * FROM pragma_index_xinfo(?, 'main')", (nome,)) if row[5]]
                if chaves == [("codigo_barras", "BINARY")]:
                    unico = True
            if not unico:
                erro("codigo_barras_sem_unique_esperado", tabela, "codigo_barras")
        fks = ler(f'PRAGMA main.foreign_key_list("{tabela}")')
        if (any(row[1] != 0 for row in fks) or
                len(fks) != len(_FKS.get(tabela, ())) or
                {tuple(row[2:8]) for row in fks} != _FKS.get(tabela, set())):
            erro("chaves_estrangeiras_incompativeis", tabela)
        if estrutura_ok:
            aptas.add(tabela)

    # Verificação lógica independente da existência da FK no DDL.
    for tabela, coluna, destino in _RELACOES:
        if {tabela, destino} <= aptas:
            if ler(f'SELECT EXISTS(SELECT 1 FROM main."{tabela}" AS f '
                   f'WHERE f."{coluna}" IS NULL OR NOT EXISTS '
                   f'(SELECT 1 FROM main."{destino}" AS p WHERE p.id=f."{coluna}"))') == [(1,)]:
                erro("referencia_logica_invalida", tabela, coluna)
    if "movimentacoes" in aptas:
        if ler("SELECT EXISTS(SELECT 1 FROM main.movimentacoes "
               "WHERE tipo IS NULL OR tipo NOT IN ('saida','retorno'))") == [(1,)]:
            erro("tipo_movimentacao_invalido", "movimentacoes", "tipo")

    estado = (EstadoEsquema.INCOMPATIVEL if erros else
              EstadoEsquema.NAO_COMPROVADO if avisos else
              EstadoEsquema.LEGADO_MIGRAVEL if migracoes else
              EstadoEsquema.ESTRUTURA_RECONHECIDA)
    return DiagnosticoEsquema(estado, tuple(erros + avisos), tuple(migracoes))
