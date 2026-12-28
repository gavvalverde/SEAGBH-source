"""DPAPI de usuário, exclusivamente Windows, sem UI ou fallback."""
import ctypes as c
from ctypes import wintypes as w
import os

from tools.licenciamento_v2.protocolo import Recusa, _exigir


class _Blob(c.Structure):
    _fields_ = [("cbData", w.DWORD), ("pbData", c.POINTER(c.c_ubyte))]


class DPAPIUsuario:
    """Usa o perfil Windows corrente, sem CRYPTPROTECT_LOCAL_MACHINE."""

    def _operar(self, dados, entropia, *, proteger):
        _exigir(os.name == "nt", "dpapi_indisponivel")
        _exigir(type(dados) is bytes and 0 < len(dados) <= 16384
                  and type(entropia) is bytes and 0 < len(entropia) <= 512,
                  "dados_dpapi_invalidos")
        crypt = c.WinDLL("crypt32", use_last_error=True)
        kernel = c.WinDLL("kernel32", use_last_error=True)
        liberar = kernel.LocalFree
        liberar.argtypes = [c.c_void_p]
        liberar.restype = c.c_void_p
        buffer = (c.c_ubyte * len(dados)).from_buffer_copy(dados)
        entropy = (c.c_ubyte * len(entropia)).from_buffer_copy(entropia)
        entrada = _Blob(len(dados), buffer)
        extra = _Blob(len(entropia), entropy)
        saida = _Blob()
        func = crypt.CryptProtectData if proteger else crypt.CryptUnprotectData
        segundo = w.LPCWSTR if proteger else c.POINTER(w.LPWSTR)
        func.argtypes = [c.POINTER(_Blob), segundo, c.POINTER(_Blob),
                         c.c_void_p, c.c_void_p, w.DWORD, c.POINTER(_Blob)]
        func.restype = w.BOOL
        try:
            ok = func(c.byref(entrada), None, c.byref(extra), None, None,
                      0x1, c.byref(saida))  # CRYPTPROTECT_UI_FORBIDDEN
            _exigir(ok and bool(saida.pbData) and 0 < saida.cbData <= 16384,
                      "dpapi_falhou")
            return c.string_at(saida.pbData, saida.cbData)
        finally:
            c.memset(buffer, 0, len(dados))
            c.memset(entropy, 0, len(entropia))
            if saida.pbData:
                # Limpeza do buffer nativo; Python não garante apagar todas as cópias.
                if not proteger:
                    c.memset(saida.pbData, 0, saida.cbData)
                liberar(c.cast(saida.pbData, c.c_void_p))

    def proteger(self, dados, entropia):
        return self._operar(dados, entropia, proteger=True)

    def desproteger(self, dados, entropia):
        return self._operar(dados, entropia, proteger=False)
