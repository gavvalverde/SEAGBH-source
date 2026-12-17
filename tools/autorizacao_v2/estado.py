"""Estado privado de replay, revogação e migração. Independente da base derivada."""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import sqlite3

from src.core._pasta_historico import PastaHistorico, caminho_privado

from .protocolo import Recusa, canonico, exigir

_BANCO = "autorizacao-v2-lab.sqlite3"
_APP = 0x53454232
_DDL = (
    """CREATE TABLE estado (
        licenca TEXT PRIMARY KEY,
        instalacao TEXT NOT NULL,
        lote INTEGER NOT NULL CHECK(lote > 0),
        remoto INTEGER NOT NULL CHECK(remoto > 0),
        fatos TEXT NOT NULL CHECK(length(fatos) = 64),
        observado INTEGER NOT NULL CHECK(observado > 0),
        piso INTEGER NOT NULL CHECK(piso IN (1, 2)),
        bloqueio TEXT CHECK(bloqueio IN ('revogada', 'excluida'))
    ) STRICT""",
    """CREATE TABLE decisoes (
        autoridade TEXT NOT NULL,
        decisao TEXT NOT NULL,
        licenca TEXT NOT NULL REFERENCES estado(licenca),
        PRIMARY KEY (autoridade, decisao)
    ) STRICT""",
)


def _resumo(checkpoint):
    f = checkpoint["fatos"]
    return (f["instalacao"], f["revisao_lote"], f["revisao_remota"],
            sha256(canonico(f)).hexdigest())


class EstadoMigracao:
    def __init__(self, pasta: Path):
        try:
            self._pasta = caminho_privado(pasta)
        except (TypeError, ValueError):
            raise Recusa("estado_indisponivel") from None

    @contextmanager
    def _transacao(self, *, criar=False):
        try:
            pasta = PastaHistorico(self._pasta, criar=criar)
            caminho = pasta.pasta / _BANCO
            if criar and pasta.arquivo(_BANCO) is None:
                try:
                    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
            exigir(pasta.arquivo(_BANCO) is not None, "estado_indisponivel")
            pasta.arquivo(_BANCO + "-journal")
            exigir(all(pasta.arquivo(_BANCO + s) is None for s in ("-wal", "-shm")),
                   "estado_indisponivel")
            with closing(sqlite3.connect(caminho.as_uri()+"?mode=rw", uri=True,
                                         isolation_level=None, timeout=5)) as db, db:
                exigir(db.execute("PRAGMA journal_mode").fetchone() == ("delete",),
                       "estado_indisponivel")
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=EXTRA")
                db.execute("BEGIN IMMEDIATE")
                app = db.execute("PRAGMA application_id").fetchone()[0]
                versao = db.execute("PRAGMA user_version").fetchone()[0]
                if (app, versao) != (_APP, 1):
                    exigir(criar and app == versao == 0 and
                           db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None,
                           "esquema_indisponivel")
                    for instrucao in _DDL:
                        db.execute(instrucao)
                    db.execute(f"PRAGMA application_id={_APP}")
                    db.execute("PRAGMA user_version=1")
                yield db
        except (OSError, sqlite3.Error):
            raise Recusa("estado_indisponivel") from None

    def _registrar_checkpoint_verificado(self, cp):
        """Persiste negativas antes de avaliar aprovação. Uma negativa é terminal."""
        lid = cp["fatos"]["licenca"]
        vinculacao = _resumo(cp)
        piso = cp["piso_protocolo"]
        observado = cp["emitida_em"]
        bloqueio = None if cp["estado"] == "ativa" else cp["estado"]
        with self._transacao(criar=True) as db:
            anterior = db.execute(
                "SELECT instalacao,lote,remoto,fatos,observado,piso,bloqueio FROM estado WHERE licenca=?",
                (lid,),
            ).fetchone()
            if anterior:
                if bloqueio or anterior[6]:
                    # A revogação autêntica conhecida vale inclusive se o checkpoint
                    # conflitar com fatos correntes. Nenhum piso ou revisão retrocede.
                    db.execute("UPDATE estado SET bloqueio=?, piso=max(piso, ?) WHERE licenca=?",
                               (anterior[6] or bloqueio, piso, lid))
                    return "bloqueado"
                exigir(vinculacao[0] == anterior[0], "troca_de_instalacao_pendente")
                exigir(vinculacao[1] >= anterior[1] and vinculacao[2] >= anterior[2]
                       and observado >= anterior[4], "checkpoint_regressivo")
                exigir(vinculacao[1] != anterior[1] or vinculacao[1:4] == anterior[1:4],
                       "checkpoint_conflitante")
                exigir(piso >= anterior[5], "piso_regressivo")
            db.execute(
                "INSERT INTO estado VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(licenca) DO UPDATE "
                "SET lote=excluded.lote,remoto=excluded.remoto,fatos=excluded.fatos,"
                "observado=excluded.observado,piso=excluded.piso,bloqueio=excluded.bloqueio",
                (lid, *vinculacao, observado, piso, bloqueio),
            )
        return "bloqueado" if bloqueio else "ativo"

    def _consumir_autorizacao_verificada(self, cp, autorizacao):
        lid = cp["fatos"]["licenca"]
        with self._transacao() as db:
            atual = db.execute(
                "SELECT instalacao,lote,remoto,fatos,observado,piso,bloqueio FROM estado WHERE licenca=?",
                (lid,),
            ).fetchone()
            exigir(atual and atual[6] is None, "licenca_bloqueada")
            exigir(atual[:6] == (*_resumo(cp), cp["emitida_em"], cp["piso_protocolo"]),
                   "checkpoint_substituido")
            exige_nova = db.execute(
                "INSERT INTO decisoes VALUES (?,?,?) ON CONFLICT(autoridade,decisao) DO NOTHING",
                (autorizacao["autoridade"], autorizacao["decisao"], lid),
            ).rowcount
            exigir(exige_nova == 1, "decisao_reutilizada")
            db.execute("UPDATE estado SET piso=2 WHERE licenca=?", (lid,))

    def piso(self, licenca):
        """Leitura diagnóstica. Estado local vazio não habilita protocolo legado."""
        with self._transacao() as db:
            row = db.execute("SELECT piso,bloqueio FROM estado WHERE licenca=?", (licenca,)).fetchone()
            exigir(row is not None, "estado_indisponivel")
            return row
