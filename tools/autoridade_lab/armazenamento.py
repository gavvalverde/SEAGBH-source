"""Registro autoritativo e espelho restaurável, sem acesso remoto."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
import sqlite3

from src.core._pasta_historico import PastaHistorico, caminho_privado
from tools.autorizacao_v2.protocolo import Recusa, canonico, exigir, identificador

_NOME = "autoridade-lab.sqlite3"
_APP = 0x53454233
_MAX_REV = 2**53 - 1
_MAX_BYTES = 4 * 1024 * 1024
_DDL = """CREATE TABLE registro (
    unico INTEGER PRIMARY KEY CHECK(unico=1),
    identidade TEXT NOT NULL,
    revisao INTEGER NOT NULL CHECK(revisao>=0),
    corpo BLOB NOT NULL
) STRICT"""


def _codificar(estado):
    corpo = canonico(estado)
    exigir(len(corpo) <= _MAX_BYTES, "limite_autoridade")
    return corpo


@contextmanager
def _abrir(pasta, *, nova=False):
    try:
        area = PastaHistorico(pasta, criar=nova)
        caminho = area.pasta / _NOME
        if nova:
            exigir(not any(area.pasta.iterdir()), "provisionamento_em_uso")
            fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        exigir(area.arquivo(_NOME) is not None, "registro_indisponivel")
        area.arquivo(_NOME + "-journal")
        exigir(all(area.arquivo(_NOME + s) is None for s in ("-wal", "-shm")),
               "journal_incompativel")
        with closing(sqlite3.connect(caminho.as_uri()+"?mode=rw", uri=True,
                                     isolation_level=None, timeout=5)) as db:
            exigir(db.execute("PRAGMA journal_mode").fetchone() == ("delete",),
                   "journal_incompativel")
            db.execute("PRAGMA synchronous=EXTRA")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN IMMEDIATE")
            if nova:
                db.execute(_DDL)
                db.execute(f"PRAGMA application_id={_APP}")
                db.execute("PRAGMA user_version=1")
            exigir(db.execute("PRAGMA application_id").fetchone() == (_APP,)
                   and db.execute("PRAGMA user_version").fetchone() == (1,)
                   and db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                   "registro_invalido")
            yield db
            # Somente o chamador confirma. Fechar descarta transação pendente.
    except (OSError, sqlite3.Error):
        raise Recusa("registro_indisponivel") from None


def _ler(db, identidade):
    linha = db.execute("SELECT identidade,revisao,corpo FROM registro WHERE unico=1").fetchone()
    exigir(linha is not None and linha[0] == identidade
           and 0 <= linha[1] <= _MAX_REV and isinstance(linha[2], bytes)
           and 0 < len(linha[2]) <= _MAX_BYTES, "registro_invalido")
    try:
        estado = json.loads(linha[2].decode("ascii"))
        exigir(type(estado) is dict and estado.keys() ==
               {"agora", "chaves", "anteriores", "licencas", "decisoes", "nonces"}
               and type(estado["agora"]) is int
               and all(type(estado[k]) is dict for k in estado if k != "agora")
               and _codificar(estado) == linha[2], "registro_invalido")
    except (ValueError, RecursionError):
        raise Recusa("registro_invalido") from None
    return linha[1], linha[2], estado


def _gravar(db, identidade, revisao, corpo):
    db.execute("INSERT INTO registro VALUES (1,?,?,?) ON CONFLICT(unico) DO UPDATE "
               "SET revisao=excluded.revisao,corpo=excluded.corpo",
               (identidade, revisao, corpo))


class RegistroAutoridade:
    """A referência independente é o único ponto de commit autoritativo.

    O espelho precisa coincidir antes de qualquer operação normal.
    As duas áreas são privadas, distintas e exclusivas da identidade.
    """

    def __init__(self, pasta, referencia, *, identidade):
        try:
            self.pasta = caminho_privado(pasta)
            self.referencia = caminho_privado(referencia)
        except (TypeError, ValueError):
            raise Recusa("caminho_inseguro") from None
        exigir(identificador(identidade) and self.pasta != self.referencia
               and not self.pasta.is_relative_to(self.referencia)
               and not self.referencia.is_relative_to(self.pasta), "contexto_invalido")
        self.identidade = identidade

    def provisionar(self, estado):
        """Ação administrativa explícita; nunca chamada na recuperação."""
        corpo = _codificar(estado)
        with _abrir(self.referencia, nova=True) as ref, _abrir(self.pasta, nova=True) as local:
            _gravar(ref, self.identidade, 0, corpo)
            _gravar(local, self.identidade, 0, corpo)
            ref.commit()
            local.commit()

    @contextmanager
    def transacao(self, *, gravar=False):
        # Ordem de locks invariável entre processos: referência, depois espelho.
        with _abrir(self.referencia) as ref, _abrir(self.pasta) as local:
            rev, corpo, estado = _ler(ref, self.identidade)
            outro = _ler(local, self.identidade)
            exigir(outro[:2] == (rev, corpo), "reconciliacao_necessaria")
            yield estado
            if gravar:
                exigir(rev < _MAX_REV, "limite_autoridade")
                novo = _codificar(estado)
                _gravar(ref, self.identidade, rev+1, novo)
                _gravar(local, self.identidade, rev+1, novo)
                # Nenhum envelope sai antes dos dois commits.
                self._confirmar_referencia(ref)
                local.commit()

    def _confirmar_referencia(self, db):
        db.commit()

    def reconciliar(self):
        """Recuperação explícita de espelho atrasado; recusa referência regressiva."""
        with _abrir(self.referencia) as ref, _abrir(self.pasta) as local:
            rev, corpo, _ = _ler(ref, self.identidade)
            anterior, antigo, _ = _ler(local, self.identidade)
            exigir(anterior <= rev and (anterior != rev or antigo == corpo),
                   "referencia_regressiva_ou_divergente")
            _gravar(local, self.identidade, rev, corpo)
            local.commit()
            return rev, sha256(corpo).hexdigest()
