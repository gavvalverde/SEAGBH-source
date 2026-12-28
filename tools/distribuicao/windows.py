"""Handles de leitura para a construção Windows. A área deve ser privada."""
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .politica import conferir_tipo, exigir


@contextmanager
def _abrir(caminho: Path, *, pasta: bool):
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    abrir = kernel.CreateFileW
    abrir.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    abrir.restype = w.HANDLE
    fechar = kernel.CloseHandle
    fechar.argtypes = [w.HANDLE]
    fechar.restype = w.BOOL
    atributos = kernel.GetFileInformationByHandleEx
    atributos.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    atributos.restype = w.BOOL

    generic_read, listar_diretorio = 0x80000000, 1
    share_read, share_write = 1, 2
    open_existing = 3
    open_reparse_point, backup_semantics = 0x00200000, 0x02000000
    # Diretórios podem receber filhos. O próprio diretório não pode ser renomeado.
    acesso = listar_diretorio if pasta else generic_read
    compartilhamento = share_read | (share_write if pasta else 0)
    flags = open_reparse_point | (backup_semantics if pasta else 0)
    handle = abrir(str(caminho), acesso, compartilhamento, None, open_existing, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = (w.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO, classe FileAttributeTagInfo.
        if not atributos(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        exigir(not info[0] & 0x400 and bool(info[0] & 0x10) == pasta, "handle_invalido")
        yield
    finally:
        if not fechar(handle):
            raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def proteger_origens(raiz_privada: Path | None = None):
    """Prende os arquivos, diretórios privados e pais imediatos externos."""
    with ExitStack() as pilha:
        abertos: set[Path] = set()

        def proteger(arquivo: Path):
            conferir_tipo(arquivo)
            if raiz_privada is not None and arquivo.is_relative_to(raiz_privada):
                pastas = [p for p in arquivo.parents if p.is_relative_to(raiz_privada)]
            else:
                pastas = [arquivo.parent]
            for pasta in reversed(pastas):
                if pasta.parent != pasta and pasta not in abertos:
                    pilha.enter_context(_abrir(pasta, pasta=True))
                    abertos.add(pasta)
            if arquivo not in abertos:
                pilha.enter_context(_abrir(arquivo, pasta=False))
                abertos.add(arquivo)

        yield proteger
