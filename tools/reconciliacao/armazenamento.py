"""SQLite privado de resultados sintéticos. O histórico de origem é somente lido."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3

from src.core._pasta_historico import PastaHistorico, caminho_privado
from src.core.historico_licencas import ErroHistorico, HistoricoLicencas

from .modelo import (
    ESTADOS, MOTIVOS, IDADE_MAXIMA, ErroReconciliacao, agrupar_confirmacoes, classificar,
    construir_evidencia, exigir, relatorio, validar_historicos_sinteticos,
)

_NOME = "reconciliacao-lab.sqlite3"
_APP = 0x53454742
_VERSAO = 1
# Valores interpolados nas declarações vêm exclusivamente dos enums do módulo.
_DDL = (
    """CREATE TABLE lotes (
        revisao INTEGER PRIMARY KEY CHECK(revisao > 0),
        agora INTEGER NOT NULL CHECK(agora > 0),
        hash_lote TEXT NOT NULL UNIQUE CHECK(length(hash_lote) = 64),
        hash_confirmacoes TEXT NOT NULL CHECK(length(hash_confirmacoes) = 64),
        revisao_remota INTEGER,
        hash_remoto TEXT,
        CHECK((revisao_remota IS NULL AND hash_remoto IS NULL) OR
              (revisao_remota IS NOT NULL AND hash_remoto IS NOT NULL
               AND revisao_remota > 0 AND length(hash_remoto) = 64))
    ) STRICT""",
    f"""CREATE TABLE casos (
        revisao INTEGER NOT NULL REFERENCES lotes(revisao),
        id TEXT NOT NULL CHECK(id GLOB 'lab-*'),
        evidencia TEXT NOT NULL CHECK(length(evidencia) = 64),
        estado TEXT NOT NULL CHECK(estado IN {ESTADOS}),
        motivo TEXT NOT NULL CHECK(motivo IN {MOTIVOS}),
        PRIMARY KEY(revisao, id)
    ) STRICT""",
    "CREATE INDEX lotes_remotos ON lotes(revisao_remota DESC) WHERE revisao_remota IS NOT NULL",
    """CREATE TABLE bloqueios (
        id TEXT PRIMARY KEY CHECK(id GLOB 'lab-*'),
        estado TEXT NOT NULL CHECK(estado IN ('revogado', 'excluido')),
        revisao INTEGER NOT NULL REFERENCES lotes(revisao)
    ) STRICT""",
)


def importar_historico_sintetico(historico, *, ativos: bytes, excluidos: bytes):
    """Importa os bytes explícitos, sem a resolução do local do histórico real."""
    validar_historicos_sinteticos(ativos, excluidos)
    try:
        return historico.migrar_fixtures(ativos=ativos, excluidos=excluidos)
    except ErroHistorico as erro:
        if erro.codigo == "id_duplicado":
            raise ErroReconciliacao("duplicado") from None
        raise ErroReconciliacao("historico_indisponivel") from None


def preparar_evidencia(historico: HistoricoLicencas, snapshot, *, revisao_lote, agora):
    """Prévia interna para vincular confirmações simuladas. É recalculada ao gravar."""
    try:
        with historico.snapshot_para_reconciliacao() as (ativos, excluidos):
            return construir_evidencia(ativos, excluidos, snapshot,
                                       revisao_lote=revisao_lote, agora=agora)
    except ErroHistorico:
        raise ErroReconciliacao("historico_indisponivel") from None


def _conferir_esquema(conn, *, gravar):
    app = conn.execute("PRAGMA application_id").fetchone()[0]
    versao = conn.execute("PRAGMA user_version").fetchone()[0]
    if (app, versao) == (_APP, _VERSAO):
        return
    exigir(gravar and app == versao == 0 and
           not conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone(),
           "esquema_incompativel")
    for instrucao in _DDL:
        conn.execute(instrucao)
    conn.execute(f"PRAGMA application_id={_APP}")
    conn.execute(f"PRAGMA user_version={_VERSAO}")


def _integridade(conn):
    exigir(conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)] and
           not conn.execute("PRAGMA foreign_key_check").fetchone(), "base_derivada_corrompida")


def _falha_sqlite(erro):
    codigo = getattr(erro, "sqlite_errorcode", 0) & 0xff
    if codigo in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "base_derivada_ocupada"
    return "falha_base_derivada"


class ReconciliacaoLaboratorio:
    def __init__(self, pasta: Path):
        try:
            self._pasta = caminho_privado(pasta)
        except (TypeError, ValueError):
            raise ErroReconciliacao("caminho_inseguro") from None

    @contextmanager
    def _transacao(self, *, gravar=False):
        try:
            pasta = PastaHistorico(self._pasta, criar=gravar)
            caminho = self._pasta / _NOME
            if pasta.arquivo(_NOME) is None and gravar:
                try:
                    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    pass  # BEGIN IMMEDIATE serializa a inicialização concorrente.
                else:
                    os.close(fd)
            exigir(pasta.arquivo(_NOME) is not None, "base_derivada_ausente")
            pasta.arquivo(_NOME + "-journal")
            exigir(all(pasta.arquivo(_NOME + s) is None for s in ("-wal", "-shm")),
                   "journal_incompativel")
            with closing(sqlite3.connect(caminho.as_uri()+"?mode=rw", uri=True,
                                         isolation_level=None, timeout=5)) as conn, conn:
                exigir(conn.execute("PRAGMA journal_mode").fetchone() == ("delete",),
                       "journal_incompativel")
                conn.execute("PRAGMA synchronous=EXTRA")
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("PRAGMA temp_store=MEMORY")
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("BEGIN IMMEDIATE" if gravar else "BEGIN")
                _conferir_esquema(conn, gravar=gravar)
                yield conn
        except sqlite3.Error as erro:
            raise ErroReconciliacao(_falha_sqlite(erro)) from None
        except OSError:
            raise ErroReconciliacao("base_derivada_indisponivel") from None

    def processar(self, historico: HistoricoLicencas, snapshot, confirmacoes=(), *, revisao_lote, agora):
        """Recalcula evidência e confirma a derivação antes de devolver agregados."""
        try:
            with historico.snapshot_para_reconciliacao() as (ativos, excluidos):
                evidencia = construir_evidencia(ativos, excluidos, snapshot,
                                                 revisao_lote=revisao_lote, agora=agora)
                decisoes, hash_confirmacoes = agrupar_confirmacoes(confirmacoes, evidencia)
                with self._transacao(gravar=True) as conn:
                    _persistir(conn, evidencia, decisoes, hash_confirmacoes)
                    resultado = _ler_relatorio(conn, evidencia.revisao)
            return resultado
        except ErroHistorico:
            raise ErroReconciliacao("historico_indisponivel") from None

    @contextmanager
    def candidato_atual(self, historico: HistoricoLicencas, snapshot, *, lid, agora):
        """Entrega apenas o caso elegível vigente enquanto as origens estão protegidas."""
        try:
            with historico.snapshot_para_reconciliacao() as (ativos, excluidos), self._transacao() as conn:
                lote = conn.execute(
                    "SELECT revisao, agora, hash_lote FROM lotes ORDER BY revisao DESC LIMIT 1"
                ).fetchone()
                exigir(lote is not None, "lote_ausente")
                revisao, avaliado_em, digest = lote
                evidencia = construir_evidencia(ativos, excluidos, snapshot,
                                                 revisao_lote=revisao, agora=avaliado_em)
                exigir(evidencia.hash_lote == digest and snapshot.autenticado_na_simulacao and
                       agora >= avaliado_em and 0 <= agora - snapshot.observado_em < IDADE_MAXIMA,
                       "evidencia_desatualizada")
                caso = next((item for item in evidencia.casos if item.id == lid), None)
                estado = conn.execute(
                    "SELECT estado, evidencia FROM casos WHERE revisao=? AND id=?", (revisao, lid)
                ).fetchone()
                exigir(caso is not None and estado == ("elegivel", caso.evidencia_sha256)
                       and not conn.execute("SELECT 1 FROM bloqueios WHERE id=?", (lid,)).fetchone(),
                       "candidato_indisponivel")
                yield evidencia, caso
        except ErroHistorico:
            raise ErroReconciliacao("historico_indisponivel") from None

    def relatorio_atual(self):
        with self._transacao() as conn:
            return _ler_relatorio(conn, conn.execute("SELECT max(revisao) FROM lotes").fetchone()[0])

    def exportar_copia_sintetica(self, destino: Path):
        """Copia a última base confirmada para outro diretório privado, sem substituição."""
        try:
            pasta = PastaHistorico(destino, criar=True)
            alvo = pasta.pasta / _NOME
            exigir(not any(pasta.pasta.iterdir()), "destino_da_copia_em_uso")
            fd = os.open(alvo, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            try:
                with self._transacao() as origem, closing(sqlite3.connect(alvo, timeout=5)) as copia:
                    _integridade(origem)
                    origem.backup(copia)
                    _integridade(copia)
                pasta.arquivo(_NOME)
            except BaseException:
                alvo.unlink()
                raise
        except sqlite3.Error as erro:
            raise ErroReconciliacao(_falha_sqlite(erro)) from None
        except ErroReconciliacao:
            raise
        except (OSError, ValueError):
            raise ErroReconciliacao("copia_indisponivel") from None


def _ler_relatorio(conn, revisao):
    exigir(revisao is not None, "lote_ausente")
    return relatorio(conn.execute("SELECT estado, motivo FROM casos WHERE revisao=?", (revisao,)))


def _persistir(conn, evidencia, decisoes, hash_confirmacoes):
    ultimo = conn.execute(
        "SELECT revisao, agora, hash_lote, hash_confirmacoes FROM lotes ORDER BY revisao DESC LIMIT 1"
    ).fetchone()
    revisao = evidencia.revisao
    if ultimo:
        exigir(revisao >= ultimo[0] and evidencia.agora >= ultimo[1], "lote_retrocedeu")
        if revisao == ultimo[0]:
            exigir(ultimo[2:] == (evidencia.hash_lote, hash_confirmacoes), "revisao_em_conflito")
            return

    snapshot = evidencia.snapshot
    remoto = (None, None)
    if snapshot.autenticado_na_simulacao:
        anterior = conn.execute(
            "SELECT revisao_remota, hash_remoto FROM lotes "
            "WHERE revisao_remota IS NOT NULL ORDER BY revisao_remota DESC LIMIT 1"
        ).fetchone()
        remoto = (snapshot.revisao, evidencia.hash_remoto)
        if anterior:
            exigir(remoto[0] >= anterior[0], "snapshot_retrocedeu")
            exigir(remoto[0] != anterior[0] or remoto[1] == anterior[1], "snapshot_em_conflito")

    conn.execute("INSERT INTO lotes VALUES (?, ?, ?, ?, ?, ?)",
                 (revisao, evidencia.agora, evidencia.hash_lote, hash_confirmacoes, *remoto))
    bloqueios = dict(conn.execute("SELECT id, estado FROM bloqueios"))
    for caso in evidencia.casos:
        estado, motivo = classificar(caso, evidencia, decisoes.get(caso.id, ()), bloqueios.get(caso.id))
        conn.execute("INSERT INTO casos VALUES (?, ?, ?, ?, ?)",
                     (revisao, caso.id, caso.evidencia_sha256, estado, motivo))
        if estado in ("revogado", "excluido") and bloqueios.get(caso.id) != estado:
            conn.execute(
                "INSERT INTO bloqueios VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE "
                "SET estado=excluded.estado, revisao=excluded.revisao", (caso.id, estado, revisao),
            )
    _integridade(conn)
