"""K70-U2C2: diário SQLite experimental, sem proteção física ou instalação."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from .atualizacao_autenticidade import (
    AlvoCandidato, EscopoAtualizacao, PisoAtualizacao, _caminho_alvo, _inteiro,
)
from . import atualizacao_transacao as modelo
from .atualizacao_ancora import MarcoDiario

_NOME = "estado-atualizacao.sqlite3"
_APLICACAO = 0x45515532
_VERSAO = 1
_TIMEOUT = 5
_MAX_REVISAO = 2**63 - 1
_DDL = """CREATE TABLE eventos (
    revisao INTEGER PRIMARY KEY CHECK(revisao >= 0),
    tipo TEXT NOT NULL CHECK(tipo IN ('bootstrap', 'preparar', 'encerrar')),
    identificador TEXT NOT NULL CHECK(length(identificador) <= 32),
    dados TEXT NOT NULL CHECK(length(dados) <= 4096),
    UNIQUE(tipo, identificador)
) STRICT"""


class ErroDiarioAtualizacao(RuntimeError):
    """Falha fechada; nunca indica autorização para substituir arquivos."""


@dataclass(frozen=True, slots=True)
class LeituraDiario:
    revisao: int
    estado: modelo.EstadoTransacao


def _json(dados):
    return json.dumps(dados, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _ler_json(dados):
    if type(dados) is not str or len(dados) > 4096:
        raise ValueError("dados")
    valor = json.loads(dados)
    if type(valor) is not list or _json(valor) != dados:
        raise ValueError("formato")
    return valor


def _bytes(identidade):
    return None if identidade is None else [identidade.comprimento, identidade.sha256]


def _identidade(valor):
    if valor is None:
        return None
    if type(valor) is not list or len(valor) != 2:
        raise ValueError("identidade")
    return modelo.IdentidadeBytes(*valor)


def _bootstrap(estado):
    e = estado.piso.escopo
    return [[e.produto, e.canal, e.plataforma, e.arquitetura], estado.caminho,
            estado.piso.sequencia, _bytes(estado.instalado)]


def _dados_alvo(alvo):
    return [alvo.sequencia, alvo.comprimento, alvo.sha256]


def _dados_fim(observacao, confirmar):
    return [_bytes(observacao.instalado), _bytes(observacao.backup),
            _bytes(observacao.snapshot), confirmar]


class DiarioAtualizacao:
    """Um escopo/caminho por diretório dedicado, fornecido por chamador confiável.

    O diretório deve existir. ACL, identidade do volume, resistência a aliases,
    restauração de cópias antigas e exclusão durante ações físicas são U2C3.
    Não usar em produção. Nenhum método acessa o banco de negócio.
    """

    def __init__(self, pasta, escopo, caminho):
        pasta = Path(pasta)
        if (not pasta.is_absolute() or type(escopo) is not EscopoAtualizacao
                or not _caminho_alvo(caminho)):
            raise ErroDiarioAtualizacao("configuracao")
        self._arquivo = pasta / _NOME
        self._escopo = escopo
        self._caminho = caminho

    def _verificar_local(self):
        p = self._arquivo
        if not p.parent.is_dir() or p.parent.is_symlink() or p.is_symlink():
            raise ErroDiarioAtualizacao("local")
        for sufixo in ("-wal", "-shm"):
            extra = p.with_name(p.name + sufixo)
            if extra.exists() or extra.is_symlink():
                raise ErroDiarioAtualizacao("modo_journal")

    def _uri(self):
        return self._arquivo.as_uri() + "?mode=rw"

    @contextmanager
    def _transacao(self, *, escrita):
        self._verificar_local()
        if not self._arquivo.is_file():
            raise ErroDiarioAtualizacao("ausente")
        try:
            with closing(sqlite3.connect(self._uri(), uri=True,
                                         timeout=_TIMEOUT, isolation_level=None)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=EXTRA")
                if (db.execute("PRAGMA journal_mode").fetchone() != ("delete",)
                        or db.execute("PRAGMA synchronous").fetchone() != (3,)
                        or db.execute("PRAGMA trusted_schema").fetchone() != (0,)):
                    raise ErroDiarioAtualizacao("configuracao_sqlite")
                db.execute("BEGIN IMMEDIATE" if escrita else "BEGIN")
                yield db
                db.commit()
        except sqlite3.Error as erro:
            # Close desfaz uma transação não confirmada; erro de commit pode
            # deixar resultado incerto. Reabrir e conferir antes de qualquer ação.
            raise ErroDiarioAtualizacao("sqlite:" + getattr(erro, "sqlite_errorname", "erro")) from None

    def inicializar(self, estado):
        """Bootstrap explícito, somente novo arquivo. Autoridade externa obrigatória."""
        if (type(estado) is not modelo.EstadoTransacao or estado.pendente is not None
                or estado.piso.escopo != self._escopo or estado.caminho != self._caminho):
            raise ErroDiarioAtualizacao("bootstrap")
        self._verificar_local()
        p = self._arquivo
        journal = p.with_name(p.name + "-journal")
        if journal.exists() or journal.is_symlink():
            raise ErroDiarioAtualizacao("journal_existente")
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except OSError:
            raise ErroDiarioAtualizacao("criacao_exclusiva") from None
        return self._inicializar_criado(estado)

    def _inicializar_criado(self, estado):
        """Somente apos criacao exclusiva do arquivo vazio pelo chamador interno."""
        # Falha de inicialização conserva o arquivo: não apagar nem recriar
        # automaticamente. Um procedimento de recuperação deve decidir o destino.
        with self._transacao(escrita=True) as db:
            db.execute(f"PRAGMA application_id={_APLICACAO}")
            db.execute(f"PRAGMA user_version={_VERSAO}")
            db.execute(_DDL)
            self._inserir(db, 0, "bootstrap", "", _bootstrap(estado))
            leitura, _ = self._reler(db)
        return leitura

    def _reler(self, db, *, resumo=None):
        if (db.execute("PRAGMA application_id").fetchone() != (_APLICACAO,)
                or db.execute("PRAGMA user_version").fetchone() != (_VERSAO,)):
            raise ErroDiarioAtualizacao("versao_ou_aplicacao")
        objetos = db.execute("SELECT name,type,tbl_name,sql FROM sqlite_schema ORDER BY name").fetchall()
        if objetos != [("eventos", "table", "eventos", _DDL),
                       ("sqlite_autoindex_eventos_1", "index", "eventos", None)]:
            raise ErroDiarioAtualizacao("esquema")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ErroDiarioAtualizacao("integridade")
        estado, usados, revisao = None, set(), -1
        try:
            for numero, tipo, ident, dados in db.execute(
                    "SELECT revisao,tipo,identificador,dados FROM eventos ORDER BY revisao"):
                if not _inteiro(numero, 0, _MAX_REVISAO) or numero != revisao + 1:
                    raise ValueError("revisao")
                valor = _ler_json(dados)
                if numero == 0:
                    if tipo != "bootstrap" or ident != "":
                        raise ValueError("bootstrap")
                    escopo, caminho, piso, instalado = valor
                    estado = modelo.EstadoTransacao(PisoAtualizacao(EscopoAtualizacao(*escopo), piso),
                                                   caminho, _identidade(instalado))
                    if (estado.piso.escopo != self._escopo or estado.caminho != self._caminho
                            or _json(_bootstrap(estado)) != dados):
                        raise ValueError("escopo")
                elif tipo == "preparar":
                    if ident in usados or estado is None:
                        raise ValueError("identificador")
                    seq, comprimento, digest = valor
                    alvo = AlvoCandidato(estado.piso.escopo, estado.caminho, seq, comprimento, digest)
                    estado = modelo.preparar(estado, ident, alvo)
                    usados.add(ident)
                elif tipo == "encerrar":
                    if estado is None or estado.pendente is None or estado.pendente.identificador != ident:
                        raise ValueError("encerramento")
                    a, b, s, confirmar = valor
                    observacao = modelo.ObservacaoArquivos(_identidade(a), _identidade(b), _identidade(s))
                    estado = modelo.encerrar(estado, estado.pendente, observacao,
                                             confirmar_candidato=confirmar)
                else:
                    raise ValueError("evento")
                if resumo is not None:
                    resumo.update(_json([numero, tipo, ident, dados]).encode("ascii") + b"\n")
                revisao = numero
            if estado is None:
                raise ValueError("ausente")
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise ErroDiarioAtualizacao("historico_invalido") from None
        return LeituraDiario(revisao, estado), usados

    @staticmethod
    def _inserir(db, revisao, tipo, ident, dados):
        if not _inteiro(revisao, 0, _MAX_REVISAO):
            raise ErroDiarioAtualizacao("revisao_esgotada")
        db.execute("INSERT INTO eventos VALUES (?,?,?,?)", (revisao, tipo, ident, _json(dados)))

    @staticmethod
    def _comparar(atual, esperado):
        if (type(esperado) is not LeituraDiario or type(esperado.estado) is not modelo.EstadoTransacao
                or not _inteiro(esperado.revisao, 0, _MAX_REVISAO) or atual != esperado):
            raise ErroDiarioAtualizacao("revisao_desatualizada")

    def ler(self):
        with self._transacao(escrita=False) as db:
            leitura, _ = self._reler(db)
        return leitura

    def marco(self):
        """Resumo canônico de todos os eventos validados no mesmo snapshot.

        Não prova autenticidade do armazenamento ou frescor de âncora externa.
        """
        resumo = sha256(b"equipalvo:diario:v1\n")
        with self._transacao(escrita=False) as db:
            leitura, _ = self._reler(db, resumo=resumo)
            resultado = MarcoDiario(leitura.revisao, leitura.estado.piso,
                                    leitura.estado.caminho, resumo.hexdigest())
        return resultado

    def preparar(self, esperado, candidato):
        with self._transacao(escrita=True) as db:
            atual, usados = self._reler(db)
            self._comparar(atual, esperado)
            if (type(candidato) is not AlvoCandidato
                    or type(candidato.escopo) is not EscopoAtualizacao):
                raise ErroDiarioAtualizacao("candidato")
            ident = uuid4().hex
            if ident in usados:
                raise ErroDiarioAtualizacao("identificador_reutilizado")
            novo = modelo.preparar(atual.estado, ident, candidato)
            revisao = atual.revisao + 1
            self._inserir(db, revisao, "preparar", ident, _dados_alvo(candidato))
        return LeituraDiario(revisao, novo)

    def encerrar(self, esperado, registro, observacao, *, confirmar_candidato):
        with self._transacao(escrita=True) as db:
            atual, _ = self._reler(db)
            self._comparar(atual, esperado)
            novo = modelo.encerrar(atual.estado, registro, observacao,
                                   confirmar_candidato=confirmar_candidato)
            revisao = atual.revisao + 1
            self._inserir(db, revisao, "encerrar", registro.identificador,
                          _dados_fim(observacao, confirmar_candidato))
        return LeituraDiario(revisao, novo)
