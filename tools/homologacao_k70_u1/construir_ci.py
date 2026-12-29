"""H2B em runner descartável: build sintético e inventário, nunca execução."""
from hashlib import sha256
import os
from pathlib import Path
import platform
import runpy
import subprocess
import sys
from uuid import uuid4
import venv


RAIZ = Path(__file__).absolute().parents[2]
PASTA = RAIZ / "tools/homologacao_k70_u1"
NOME = "SEAGBH-HML-K70-U1.exe"
SHA_ACL = "f734e1be6a818b77860b97c11df8fa7d941cc921f5ee5caf5ff07a2731b38fc8"


def executar(*args, cwd, env=None, timeout=180):
    subprocess.run([str(a) for a in args], cwd=cwd, env=env, timeout=timeout, check=True)


def digest(caminho):
    with caminho.open("rb") as arquivo:
        from hashlib import file_digest
        return file_digest(arquivo, "sha256").hexdigest()


def inventario(obj, permitidos):
    """Valida origens de arquivos; opções de runtime têm contrato separado."""
    if not isinstance(obj, (tuple, list)):
        return
    if (len(obj) == 3 and all(isinstance(x, str) for x in obj)
            and obj[2].isupper()):
        nome, origem, tipo = obj
        print(f"{tipo} {nome} <- {origem}", flush=True)
        if tipo == "OPTION":
            if (nome, origem) != ("pyi-contents-directory _internal", ""):
                raise ValueError("opção de runtime fora do inventário")
            return
        if tipo not in {"DATA", "PYSOURCE", "PYMODULE", "BINARY", "EXTENSION",
                        "PYZ", "EXECUTABLE"}:
            raise ValueError(f"tipo de entrada não previsto: {tipo}")
        if not origem or not Path(origem).is_absolute():
            raise ValueError(f"origem inválida: {nome}")
        origem_real = Path(origem).resolve(strict=True)
        if not origem_real.is_file() or not any(
                origem_real.is_relative_to(p.resolve()) for p in permitidos):
            raise ValueError(f"origem fora do inventário de build: {nome}")
        return
    for item in obj:
        inventario(item, permitidos)


def main():
    if (os.name != "nt" or sys.version_info[:2] != (3, 12)
            or platform.machine().upper() != "AMD64"
            or os.environ.get("GITHUB_ACTIONS") != "true"):
        raise SystemExit("H2B exclusivo do runner Windows descartável")
    # Não carregar licenciamento, configuração, GUI ou dados do checkout.
    fonte = RAIZ / "src/core/_acl_historico_windows.py"
    if sha256(fonte.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != SHA_ACL:
        raise ValueError("fonte ACL divergente")
    acl = runpy.run_path(str(fonte))
    # RUNNER_TEMP pode estar em volume de trabalho com dono não confiável.
    # Usar o perfil local, como as regressões de ACL; não relaxar a política.
    pai = Path(os.environ["LOCALAPPDATA"])
    # Reusar o validador de caminhos já revisado, sem executar sua CLI.
    insumos = runpy.run_path(str(PASTA / "preparar.py"))
    insumos["_conferir_diretorio"](pai)
    acl["validar_volume"](pai.anchor)
    sid = acl["operador"]()
    for ancestral in (*reversed(pai.parents), pai):
        try:
            acl["validar_acl"](ancestral, sid, privado=False, diretorio=True)
        except PermissionError as erro:
            raise PermissionError(f"ancestral do perfil recusado: nível {len(ancestral.parts)}") from erro
    raiz = pai / ("k70-h2b-" + uuid4().hex)
    acl["criar_privado"](raiz, sid)
    acl["validar_acl"](raiz, sid, privado=True, diretorio=True)

    for variante in ("anterior", "candidata"):
        executar(sys.executable, "-I", "-B", PASTA / "preparar.py", variante,
                 raiz / variante, cwd=raiz)

    # O preparador já conferiu o lock contra o digest aprovado.
    lock = raiz / "anterior" / "requirements-build-windows.txt"
    ambiente = raiz / "venv"
    venv.EnvBuilder(with_pip=True).create(ambiente)
    python = ambiente / "Scripts/python.exe"
    wheels = raiz / "wheels"
    wheels.mkdir()
    windows = Path(os.environ["SystemRoot"]).resolve()
    python_base = Path(sys.base_prefix).resolve()
    # A busca de DLLs do PyInstaller não deve alcançar SDKs de terceiros
    # preinstalados no runner (por exemplo, o JDK e seu runtime C).
    caminhos = (ambiente / "Scripts", python_base, python_base / "DLLs",
                windows / "System32", windows)
    env = dict(os.environ, TMP=str(raiz), TEMP=str(raiz), TMPDIR=str(raiz),
               PATH=os.pathsep.join(map(str, caminhos)),
               PYINSTALLER_CONFIG_DIR=str(raiz / "pyinstaller-cache"))
    executar(python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check",
             "--no-input", "download", "--only-binary=:all:", "--require-hashes",
             "--index-url", "https://pypi.org/simple", "--dest", wheels, "-r", lock,
             cwd=raiz, env=env)
    executar(python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check",
             "--no-input", "install", "--no-index", "--find-links", wheels,
             "--only-binary=:all:", "--require-hashes", "-r", lock, cwd=raiz, env=env)
    executar(python, "-I", "-B", "-m", "pip", "--isolated", "check", cwd=raiz, env=env)
    executar(python, "-I", "-B", "-m", "pip", "--isolated", "list", "--format=freeze",
             cwd=raiz, env=env)
    print("Python:", sys.version, flush=True)
    hashes = {}
    for variante in ("anterior", "candidata"):
        executar(python, "-I", "-B", PASTA / "preparar.py", "--construir", variante,
                 raiz / variante, cwd=raiz, env=env, timeout=300)
        build = raiz / (variante + "-build")
        dist = build / "dist"
        if {p.name for p in dist.iterdir()} != {NOME}:
            raise ValueError("saída distinta de onefile esperado")
        exe = dist / NOME
        insumos["_exigir_tipo"](exe, diretorio=False)
        hashes[variante] = digest(exe)
        print(f"H2B {variante} SHA256={hashes[variante]} bytes={exe.stat().st_size}", flush=True)
        # Inventário completo para revisão. O viewer lê o arquivo, não o executa.
        executar(ambiente / "Scripts/pyi-archive_viewer.exe", "-l", "-r", exe,
                 cwd=raiz, env=env)
        # Conferir os arquivos TOC gerados, sem executar seu conteúdo.
        import ast
        for toc in sorted((build / "work").rglob("*.toc")):
            dados = ast.literal_eval(toc.read_text(encoding="utf-8"))
            print(f"TOC {variante}/{toc.name}", flush=True)

            permitidos = (raiz / variante / "pacote", python_base,
                          ambiente / "Lib/site-packages/PyInstaller",
                          windows / "System32", build / "work")
            inventario(dados, permitidos)
        if digest(exe) != hashes[variante]:
            raise ValueError("artefato alterado durante inventário")
    if hashes["anterior"] == hashes["candidata"]:
        raise ValueError("variantes indistinguíveis")
    print("H2B: dois builds inventariados; revisão de conteúdo pendente; nenhum executado.",
          flush=True)


if __name__ == "__main__":
    main()
