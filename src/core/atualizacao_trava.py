"""K70-U2C3B1: trava experimental por handle NTFS; não instala ou provisiona."""
from contextlib import contextmanager
import os
from pathlib import PureWindowsPath
import re

_NOME = "atualizacao.lock"
_SISTEMA = "S-1-5-18"
_ADMINISTRADORES = "S-1-5-32-544"
_TOTAL = 0x1F01FF


class ErroTravaAtualizacao(RuntimeError):
    """Falha fechada, sem caminho ou SID na mensagem."""


def _caminho(pasta):
    try:
        texto = os.fspath(pasta)
    except TypeError:
        raise ErroTravaAtualizacao("caminho") from None
    if (type(texto) is not str or not re.match(r"^[A-Za-z]:\\", texto)
            or len(texto) + len(_NOME) + 1 >= 260):
        raise ErroTravaAtualizacao("caminho")
    partes = texto[3:].split("\\")
    for parte in partes:
        if (not parte or parte.endswith((".", " "))
                or any(ord(c) < 32 or c in '<>:"/|?*' for c in parte)
                or PureWindowsPath(parte).is_reserved()):
            raise ErroTravaAtualizacao("caminho")
    return PureWindowsPath(texto)


def _validar_objeto(tipo, atributos, links, tamanho, *, diretorio):
    if (tipo != 1 or atributos & 0x400  # FILE_TYPE_DISK, REPARSE_POINT
            or bool(atributos & 0x10) != diretorio
            or (not diretorio and (links != 1 or tamanho != 0))):
        raise ErroTravaAtualizacao("objeto")


def _validar_descritor(dono, protegido, aces, sid, *, diretorio):
    confiaveis = {sid, _SISTEMA, _ADMINISTRADORES}
    if dono not in ({sid} if diretorio else confiaveis) or (diretorio and not protegido):
        raise ErroTravaAtualizacao("acl")
    permissao = False
    for tipo, flags, mascara, beneficiario in aces:
        # Rejeitar ACEs desconhecidas, DENY e concessões para outros SIDs.
        if tipo != 0 or beneficiario not in confiaveis:
            raise ErroTravaAtualizacao("acl")
        if (beneficiario == sid and not flags & 0x08 and mascara & _TOTAL == _TOTAL
                and (not diretorio or flags & 3 == 3)):
            permissao = True
    if not permissao:
        raise ErroTravaAtualizacao("acl")


class _Windows:
    """APIs nativas carregadas apenas no Windows; helpers ACL já existentes."""

    def __init__(self):
        from ctypes import POINTER, Structure, WinDLL, c_void_p
        from ctypes.wintypes import BOOL, DWORD, FILETIME, HANDLE, LPCWSTR, WORD
        from . import _acl_historico_windows as acl

        class Info(Structure):
            _fields_ = [("atributos", DWORD), ("criacao", FILETIME),
                        ("acesso", FILETIME), ("escrita", FILETIME),
                        ("volume", DWORD), ("alto", DWORD), ("baixo", DWORD),
                        ("links", DWORD), ("id_alto", DWORD), ("id_baixo", DWORD)]

        self._acl, self._Info = acl, Info
        kernel = WinDLL("kernel32", use_last_error=True)
        advapi = WinDLL("advapi32", use_last_error=True)
        api = acl._api
        self._abrir = api(kernel, "CreateFileW", HANDLE, LPCWSTR, DWORD, DWORD,
                          c_void_p, DWORD, DWORD, HANDLE)
        self._fechar = api(kernel, "CloseHandle", BOOL, HANDLE)
        self._info = api(kernel, "GetFileInformationByHandle", BOOL, HANDLE, POINTER(Info))
        self._tipo = api(kernel, "GetFileType", DWORD, HANDLE)
        ptr = POINTER(c_void_p)
        self._seguranca = api(advapi, "GetSecurityInfo", DWORD, HANDLE, DWORD, DWORD,
                              ptr, ptr, ptr, ptr, ptr)

    @contextmanager
    def abrir(self, caminho, *, diretorio):
        from ctypes import c_void_p, get_last_error
        # READ_CONTROL + FILE_READ_ATTRIBUTES; trava com GENERIC_READ para
        # garantir conflito de compartilhamento com outro participante.
        acesso = 0x20080 if diretorio else 0x80020000
        compartilhamento = 3 if diretorio else 0  # nunca FILE_SHARE_DELETE
        flags = 0x00200000 | (0x02000000 if diretorio else 0)
        h = self._abrir(str(caminho), acesso, compartilhamento, None, 3, flags, None)
        if h is None or h == c_void_p(-1).value:
            codigo = get_last_error()
            raise ErroTravaAtualizacao("ocupada" if codigo in (32, 33) else "abertura")
        try:
            yield h
        finally:
            if not self._fechar(h):
                raise ErroTravaAtualizacao("fechamento")

    def identidade(self, h, *, diretorio):
        from ctypes import byref
        info = self._Info()
        if not self._info(h, byref(info)):
            raise ErroTravaAtualizacao("informacao")
        _validar_objeto(self._tipo(h), info.atributos, info.links,
                        (info.alto << 32) | info.baixo, diretorio=diretorio)
        return info.volume, (info.id_alto << 32) | info.id_baixo

    def validar_acl(self, h, sid, *, diretorio):
        from ctypes import POINTER, addressof, byref, c_void_p, cast
        from ctypes.wintypes import DWORD, WORD
        a = self._acl
        dono, dacl, descritor = c_void_p(), c_void_p(), c_void_p()
        erro = self._seguranca(h, 1, 5, byref(dono), None, byref(dacl), None, byref(descritor))
        if erro:
            raise ErroTravaAtualizacao("acl")
        try:
            if not dono or not dacl or not descritor:
                raise ErroTravaAtualizacao("acl")
            controle, revisao = WORD(), DWORD()
            if not a._get_control(descritor, byref(controle), byref(revisao)):
                raise ErroTravaAtualizacao("acl")
            aces = []
            for i in range(cast(dacl, POINTER(a._Acl)).contents.quantidade):
                endereco = c_void_p()
                if not a._get_ace(dacl, i, byref(endereco)):
                    raise ErroTravaAtualizacao("acl")
                ace = cast(endereco, POINTER(a._Ace)).contents
                if ace.tipo != 0:
                    raise ErroTravaAtualizacao("acl")
                aces.append((ace.tipo, ace.flags, ace.mascara,
                             a._sid_texto(addressof(ace) + a._Ace.sid.offset)))
            _validar_descritor(a._sid_texto(dono), bool(controle.value & 0x1000),
                               aces, sid, diretorio=diretorio)
        finally:
            if descritor:
                a._liberar(descritor)


@contextmanager
def adquirir(pasta):
    """Trava arquivo existente vazio e privado; não cria, apaga ou escreve.

    Somente Windows/NTFS. Ancestrais devem ser previamente confiáveis;
    esta etapa não prova essa condição nem protege o diário/cache. Todos os
    participantes precisam usar o mesmo diretório provisionado. Não é uma
    capacidade de instalação e não resiste a um SID autorizado comprometido.
    """
    if os.name != "nt":
        raise ErroTravaAtualizacao("plataforma")
    caminho = _caminho(pasta)
    win = _Windows()
    try:
        win._acl.validar_volume(caminho.anchor)
        sid = win._acl.operador()
    except OSError:
        raise ErroTravaAtualizacao("volume_ou_identidade") from None
    with win.abrir(caminho, diretorio=True) as raiz:
        volume, _ = win.identidade(raiz, diretorio=True)
        win.validar_acl(raiz, sid, diretorio=True)
        with win.abrir(caminho / _NOME, diretorio=False) as arquivo:
            if win.identidade(arquivo, diretorio=False)[0] != volume:
                raise ErroTravaAtualizacao("volume")
            win.validar_acl(arquivo, sid, diretorio=False)
            yield
