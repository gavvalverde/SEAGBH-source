"""Política SEG-01A. As referências pertencem ao processo revisor, nunca ao EXE."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import unicodedata


class Recusa(ValueError):
    """Somente códigos constantes podem chegar ao log ou à interface."""


def exigir(condicao, codigo):
    if not condicao:
        raise Recusa(codigo)


RECURSOS = ("seaghb_icon.ico", "ui/styles_dark.qss", "ui/styles_light.qss")
FONTES = (
    "main_qt.py", "core/__init__.py", "core/_acl_historico_windows.py",
    "core/_instalador_atualizacao.py", "core/atualizacao.py", "core/backup_sqlite.py",
    "core/barreira_sqlite.py", "core/conexao_sqlite_protegida.py", "core/cores.py",
    "core/database.py", "core/datas_eventos.py", "core/licenca.py", "core/versao.py",
    "ui/__init__.py", "ui/consulta_database_thread.py", "ui/dialogs.py",
    "ui/dialogs_utils.py", "ui/licenca_dialog.py", "ui/main_window.py",
    "ui/splash_screen.py", "ui/tab_dashboard.py", "ui/tab_equipamentos.py",
    "ui/tab_eventos.py", "ui/tab_manutencao.py", "ui/tab_relatorios.py",
)
MARCA = "equipalvo-origem.json"
VARIANTE = "equipalvo-windows-amd64"
MAX_ARQUIVO = 256 * 1024 * 1024
_RESERVADO = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[0-9]|lpt[0-9])")
_PRIVADOS = {
    "backup", "backups", "relatorio", "relatorios", "reports", "historico",
    "historicos", "credentials", "credenciais", "secrets", ".git", ".vscode",
}
_EXTENSOES = (
    ".db", ".db3", ".sqlite", ".sqlite3", "-wal", "-shm", "-journal",
    ".bak", ".dump", ".sql", ".pdf", ".csv", ".xlsx", ".pem", ".pfx",
    ".key", ".ini", ".toml", ".yaml", ".yml", ".kdbx", ".p12", ".dat", ".backup", ".env", ".7z", ".rar", ".tar", ".gz",
)


def nome_seguro(nome: str) -> str:
    """Aceita separadores do escritor Windows. Nunca corrige traversal ou aliases."""
    exigir(isinstance(nome, str) and 0 < len(nome) <= 512, "nome_invalido")
    exigir(unicodedata.normalize("NFKC", nome) == nome, "unicode_ambiguo")
    exigir(not any(c in nome for c in "∕⁄∖⧵⧸"), "separador_ambiguo")
    exigir(not ("/" in nome and "\\" in nome), "separadores_mistos")
    nome = nome.replace("\\", "/")
    for parte in nome.split("/"):
        exigir(parte and len(parte) <= 255 and parte == parte.strip()
               and not parte.endswith("."), "componente_invalido")
        exigir(all(c not in '<>:"|?*~' and unicodedata.category(c)[0] != "C"
                   and (not c.isspace() or c == " ") for c in parte), "caractere_invalido")
        chave = parte.casefold()
        exigir(not _RESERVADO.fullmatch(chave.split(".")[0].rstrip()), "dispositivo")
        simples = "".join(c for c in unicodedata.normalize("NFD", chave)
                          if not unicodedata.combining(c))
        exigir(simples not in _PRIVADOS and not simples.startswith(
            (".env", ".licenca", "historico_", "historico-", "service_account",
             "service-account", "credentials.", "secrets.", "config.", "firebase-admin", "backup_", "relatorio_")
        ) and not simples.endswith(_EXTENSOES), "categoria_privada")
    exigir(not nome.lower().endswith(".zip") or nome == "base_library.zip", "arquivo_composto")
    return nome


def conferir_tipo(caminho: Path, *, pasta=False):
    exigir(caminho.is_absolute() and ".." not in caminho.parts
           and not str(caminho).startswith(("\\\\", "//")), "caminho_invalido")
    for atual in (*reversed(caminho.parents), caminho):
        info = atual.lstat()
        exigir(not getattr(info, "st_file_attributes", 0) & 0x400
               and not stat.S_ISLNK(info.st_mode), "link")
        if atual != caminho or pasta:
            exigir(stat.S_ISDIR(info.st_mode), "diretorio_invalido")
        else:
            exigir(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "arquivo_invalido")
            exigir(info.st_size <= MAX_ARQUIVO, "arquivo_grande")
    return info


def ler(caminho: Path) -> bytes:
    antes = conferir_tipo(caminho)
    with caminho.open("rb") as arquivo:
        dados = arquivo.read(antes.st_size + 1)
    depois = conferir_tipo(caminho)
    exigir(len(dados) == antes.st_size == depois.st_size and
           (antes.st_dev, antes.st_ino, antes.st_mtime_ns) ==
           (depois.st_dev, depois.st_ino, depois.st_mtime_ns), "arquivo_alterado")
    return dados


def digest(dados: bytes) -> str:
    return sha256(dados).hexdigest()


def canonico(objeto) -> bytes:
    return json.dumps(objeto, ensure_ascii=True, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


@dataclass(frozen=True)
class Identidade:
    commit: str
    versao: str
    variante: str

    def validar(self):
        exigir(re.fullmatch("[0-9a-f]{40}", self.commit)
               and re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)",
                                self.versao, re.ASCII)
               and self.variante == VARIANTE, "identidade_invalida")


@dataclass(frozen=True)
class Membro:
    nome: str
    tipo: str
    tamanho: int
    sha256: str


@dataclass(frozen=True)
class Plano:
    identidade: Identidade
    insumos: dict[str, str]
    # (coleção Analysis, destino) -> (tipo PyInstaller, digest da origem)
    analise: dict[tuple[str, str], tuple[str, str]]
    membros: tuple[Membro, ...]
    bootloader: str

    def marca(self) -> bytes:
        self.identidade.validar()
        return canonico({"commit": self.identidade.commit, "versao": self.identidade.versao,
                         "variante": self.identidade.variante,
                         "insumos_sha256": digest(canonico(self.insumos))})

    def manifesto_sha256(self) -> str:
        return digest(canonico({
            "origem": self.marca().decode("ascii"), "bootloader": self.bootloader,
            "analise": sorted((g, n, t, h) for (g, n), (t, h) in self.analise.items()),
            "membros": [vars(m) for m in self.membros],
        }))


@dataclass(frozen=True)
class Liberacao:
    plano: Plano
    manifesto_sha256: str
    executavel_sha256: str
    url: str


# Nenhum perfil real homologado. Só alterar em revisão independente da construção.
# Não há opção de CLI, variável de ambiente ou arquivo vizinho que os habilite.
PLANO_BUILD: Plano | None = None
LIBERACAO: Liberacao | None = None
