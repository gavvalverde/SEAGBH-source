"""K70-U2C3B1: trava experimental por handle NTFS; não instala ou provisiona."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import PureWindowsPath
import re

_NOME = "atualizacao.lock"
_SISTEMA = "S-1-5-18"
_ADMINISTRADORES = "S-1-5-32-544"
_TOTAL = 0x1F01FF
_TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
# Leitura, travessia e criação de filhos. Nunca controle do próprio diretório
# ou remoção de filhos. Não descontar DENY de concessões potencialmente amplas.
_DIREITOS_ANCESTRAL = 0x80000000 | 0x20000000 | 0x1200AF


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


def _validar_objeto(tipo, atributos, links, tamanho, *, diretorio, vazio=True):
    if (tipo != 1 or atributos & 0x400  # FILE_TYPE_DISK, REPARSE_POINT
            or bool(atributos & 0x10) != diretorio
            or (not diretorio and (links != 1 or (vazio and tamanho != 0)))):
        raise ErroTravaAtualizacao("objeto")


def _validar_descritor(dono, protegido, aces, sid, *, diretorio, filho_privado=False):
    confiaveis = {sid, _SISTEMA, _ADMINISTRADORES}
    if dono not in ({sid} if diretorio else confiaveis) or (diretorio and not protegido and not filho_privado):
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


def _validar_ancestral(dono, aces, sid):
    confiaveis = {sid, _SISTEMA, _ADMINISTRADORES, _TRUSTED_INSTALLER}
    if dono not in confiaveis or not aces:
        raise ErroTravaAtualizacao("acl_ancestral")
    for tipo, flags, mascara, beneficiario in aces:
        if tipo not in (0, 1):
            raise ErroTravaAtualizacao("acl_ancestral")
        if (tipo == 0 and not flags & 0x08 and beneficiario not in confiaveis
                and mascara & ~_DIREITOS_ANCESTRAL):
            raise ErroTravaAtualizacao("acl_ancestral")


def _raiz_guid(nome):
    if not re.fullmatch(r"\\\\\?\\Volume\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}\\", nome, re.I | re.ASCII):
        raise ErroTravaAtualizacao("raiz_volume")
    return nome


class _Windows:
    """APIs nativas carregadas apenas no Windows; helpers ACL já existentes."""

    def __init__(self):
        from ctypes import POINTER, Structure, WinDLL, c_longlong, c_void_p
        from ctypes.wintypes import BOOL, DWORD, FILETIME, HANDLE, LPCWSTR, LPWSTR, WORD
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
        self._ler = api(kernel, "ReadFile", BOOL, HANDLE, c_void_p, DWORD,
                        POINTER(DWORD), c_void_p)
        self._escrever = api(kernel, "WriteFile", BOOL, HANDLE, c_void_p, DWORD,
                             POINTER(DWORD), c_void_p)
        self._flush = api(kernel, "FlushFileBuffers", BOOL, HANDLE)
        self._posicionar = api(kernel, "SetFilePointerEx", BOOL, HANDLE, c_longlong,
                               POINTER(c_longlong), DWORD)
        self._atributos = api(kernel, "GetFileAttributesW", DWORD, LPCWSTR)
        self._nome = api(kernel, "GetFinalPathNameByHandleW", DWORD, HANDLE,
                         LPWSTR, DWORD, DWORD)
        ptr = POINTER(c_void_p)
        self._seguranca = api(advapi, "GetSecurityInfo", DWORD, HANDLE, DWORD, DWORD,
                              ptr, ptr, ptr, ptr, ptr)

    @contextmanager
    def abrir(self, caminho, *, diretorio, estabilizar=False, criar=False, escrever=False,
              somente_leitura=False):
        from ctypes import c_void_p, get_last_error
        # READ_CONTROL + FILE_READ_ATTRIBUTES; trava com GENERIC_READ para
        # garantir conflito de compartilhamento com outro participante.
        acesso = 0x20080 if diretorio else 0x80020000
        if diretorio and estabilizar:
            acesso |= 1  # FILE_LIST_DIRECTORY, participa das regras de share.
        compartilhamento = 3 if diretorio or estabilizar else 0  # nunca FILE_SHARE_DELETE
        flags = 0x00200000 | (0x02000000 if diretorio else 0)
        if somente_leitura:
            if diretorio or estabilizar or criar or escrever:
                raise ErroTravaAtualizacao("modo_snapshot")
            compartilhamento = 1  # FILE_SHARE_READ; WinTrust pode ler, nunca escrever/remover
        if escrever:
            if not criar or diretorio or estabilizar:
                raise ErroTravaAtualizacao("criacao_exclusiva")
            acesso |= 0x40000000  # GENERIC_WRITE, somente CREATE_NEW e share zero
        if criar and diretorio:
            raise ErroTravaAtualizacao("criacao_exclusiva")
        # CREATE_NEW, nunca OPEN_ALWAYS/CREATE_ALWAYS; ACL herdada do pai privado.
        h = self._abrir(str(caminho), acesso, compartilhamento, None,
                        1 if criar else 3, flags, None)
        if h is None or h == c_void_p(-1).value:
            codigo = get_last_error()
            if criar:
                raise ErroTravaAtualizacao("criacao_exclusiva")
            raise ErroTravaAtualizacao("ocupada" if codigo in (32, 33) else "abertura")
        try:
            yield h
        finally:
            if not self._fechar(h):
                raise ErroTravaAtualizacao("fechamento")

    def criar_diretorio_exclusivo(self, nome, sid):
        from ctypes import byref, c_void_p, sizeof
        a = self._acl
        descritor = c_void_p()
        regra = f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)"
        if not a._sddl(regra, 1, byref(descritor), None):
            raise ErroTravaAtualizacao("criacao_diretorio")
        try:
            atributos = a._Atributos(sizeof(a._Atributos), descritor, False)
            # Qualquer erro, inclusive ERROR_ALREADY_EXISTS, impede bootstrap.
            if not a._criar(str(nome), byref(atributos)):
                raise ErroTravaAtualizacao("criacao_diretorio")
        finally:
            a._liberar(descritor)

    def identidade(self, h, *, diretorio, vazio=True):
        from ctypes import byref
        info = self._Info()
        if not self._info(h, byref(info)):
            raise ErroTravaAtualizacao("informacao")
        _validar_objeto(self._tipo(h), info.atributos, info.links,
                        (info.alto << 32) | info.baixo, diretorio=diretorio, vazio=vazio)
        return info.volume, (info.id_alto << 32) | info.id_baixo

    def escrever_novo(self, h, dados):
        """Handle sincrono novo e exclusivo; flush e reposicionamento para releitura."""
        from ctypes import byref, create_string_buffer
        from ctypes.wintypes import DWORD
        self.identidade(h, diretorio=False)  # exige arquivo vazio
        if type(dados) is not bytes or not dados:
            raise ErroTravaAtualizacao("escrita")
        for inicio in range(0, len(dados), 65536):
            trecho = dados[inicio:inicio + 65536]
            buffer = create_string_buffer(trecho)
            quantidade = DWORD()
            if (not self._escrever(h, buffer, len(trecho), byref(quantidade), None)
                    or quantidade.value != len(trecho)):
                raise ErroTravaAtualizacao("escrita")
        if not self._flush(h):
            raise ErroTravaAtualizacao("flush_custodia")
        if not self._posicionar(h, 0, None, 0):
            raise ErroTravaAtualizacao("posicao_custodia")

    def hash_sha256(self, h, tamanho):
        """Hash integral por handle retido, memoria limitada, sem reabrir por nome."""
        from ctypes import byref, create_string_buffer
        from ctypes.wintypes import DWORD
        from hashlib import sha256
        if type(tamanho) is not int or not 0 < tamanho <= 1024**3:
            raise ErroTravaAtualizacao("tamanho_snapshot")
        antes = self._Info()
        if not self._info(h, byref(antes)):
            raise ErroTravaAtualizacao("informacao")
        if ((antes.alto << 32) | antes.baixo) != tamanho:
            raise ErroTravaAtualizacao("tamanho_snapshot")
        if not self._posicionar(h, 0, None, 0):
            raise ErroTravaAtualizacao("posicao_snapshot")
        digest, total = sha256(), 0
        buffer = create_string_buffer(65536)
        while True:
            quantidade = DWORD()
            pedido = min(len(buffer), tamanho + 1 - total)
            if not self._ler(h, buffer, pedido, byref(quantidade), None):
                raise ErroTravaAtualizacao("leitura")
            if not quantidade.value:
                break
            total += quantidade.value
            if total > tamanho:
                raise ErroTravaAtualizacao("tamanho_snapshot")
            digest.update(buffer.raw[:quantidade.value])
        depois = self._Info()
        if not self._info(h, byref(depois)):
            raise ErroTravaAtualizacao("informacao")
        if (total != tamanho
                or (antes.alto, antes.baixo, antes.escrita.dwLowDateTime, antes.escrita.dwHighDateTime)
                != (depois.alto, depois.baixo, depois.escrita.dwLowDateTime, depois.escrita.dwHighDateTime)):
            raise ErroTravaAtualizacao("leitura_instavel")
        if not self._posicionar(h, 0, None, 0):
            raise ErroTravaAtualizacao("posicao_snapshot")
        return digest.hexdigest()

    def ler_limitado(self, h, limite):
        """Le handle sincrono recem-aberto, sem reabrir por nome."""
        from ctypes import byref, create_string_buffer
        from ctypes.wintypes import DWORD
        antes = self._Info()
        if not self._info(h, byref(antes)):
            raise ErroTravaAtualizacao("informacao")
        tamanho = (antes.alto << 32) | antes.baixo
        if tamanho > limite:
            raise ErroTravaAtualizacao("limite_captura")
        dados = bytearray()
        buffer = create_string_buffer(65536)
        while True:
            quantidade = DWORD()
            pedido = min(len(buffer), limite + 1 - len(dados))
            if not self._ler(h, buffer, pedido, byref(quantidade), None):
                raise ErroTravaAtualizacao("leitura")
            if quantidade.value == 0:
                break
            dados.extend(buffer.raw[:quantidade.value])
            if len(dados) > limite:
                raise ErroTravaAtualizacao("limite_captura")
        depois = self._Info()
        if not self._info(h, byref(depois)):
            raise ErroTravaAtualizacao("informacao")
        if (len(dados) != tamanho
                or (antes.alto, antes.baixo, antes.escrita.dwLowDateTime, antes.escrita.dwHighDateTime)
                != (depois.alto, depois.baixo, depois.escrita.dwLowDateTime, depois.escrita.dwHighDateTime)):
            raise ErroTravaAtualizacao("leitura_instavel")
        return bytes(dados)

    def ausente(self, nome):
        from ctypes import get_last_error
        atributos = self._atributos(nome)
        if atributos != 0xFFFFFFFF:
            return False
        if get_last_error() == 2:  # ERROR_FILE_NOT_FOUND, nao PATH_NOT_FOUND
            return True
        raise ErroTravaAtualizacao("atributos")

    def nome(self, h):
        from ctypes import create_unicode_buffer
        buffer = create_unicode_buffer(32768)
        n = self._nome(h, buffer, len(buffer), 1)  # VOLUME_NAME_GUID, normalizado
        if not 0 < n < len(buffer):
            raise ErroTravaAtualizacao("nome_final")
        return buffer.value

    def validar_acl(self, h, sid, *, diretorio, ancestral=False, filho_privado=False):
        # Somente filho sob pai privado protegido e retido; todos os ACEs
        # continuam restritos. Nao usar para raiz da area privada.
        if filho_privado and (not diretorio or ancestral):
            raise ErroTravaAtualizacao("acl")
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
                if ace.tipo not in ((0, 1) if ancestral else (0,)):
                    raise ErroTravaAtualizacao("acl")
                aces.append((ace.tipo, ace.flags, ace.mascara,
                             a._sid_texto(addressof(ace) + a._Ace.sid.offset)))
            if ancestral:
                _validar_ancestral(a._sid_texto(dono), aces, sid)
            else:
                _validar_descritor(a._sid_texto(dono), bool(controle.value & 0x1000),
                                   aces, sid, diretorio=diretorio, filho_privado=filho_privado)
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


def _filhos(win, pilha, nome, volume, partes, sid, *, identidades=None, todos_ancestrais=False):
    """Prefixo já aberto e validado; cada segmento é inspecionado e mantido."""
    for i, parte in enumerate(partes):
        nome = nome.rstrip("\\") + "\\" + parte
        h = pilha.enter_context(win.abrir(nome, diretorio=True, estabilizar=True))
        identidade = win.identidade(h, diretorio=True)
        if identidade[0] != volume:
            raise ErroTravaAtualizacao("volume")
        if win.nome(h) != nome:
            raise ErroTravaAtualizacao("nome_final")
        win.validar_acl(h, sid, diretorio=True, ancestral=todos_ancestrais or i < len(partes) - 1)
        if identidades is not None:
            identidades.append(identidade[1])
    return nome


@contextmanager
def _cadeia(pasta):
    """Ensaio de cadeia NTFS e trava; devolve nome GUID, não autorização.

    Diretório e trava existentes, nomes canônicos e ancestrais acessíveis.
    Não provisiona nem abre diário/cache. SID autorizado e administradores
    são confiáveis; não substitui abertura relativa a handle ou âncora externa.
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
    with ExitStack() as pilha:
        raiz = pilha.enter_context(win.abrir(caminho.anchor, diretorio=True, estabilizar=True))
        volume, _ = win.identidade(raiz, diretorio=True)
        nome = _raiz_guid(win.nome(raiz))
        try:
            win._acl.validar_volume(nome)
        except OSError:
            raise ErroTravaAtualizacao("volume_ou_identidade") from None
        win.validar_acl(raiz, sid, diretorio=True, ancestral=True)
        identidades = []
        nome = _filhos(win, pilha, nome, volume, caminho.parts[1:], sid,
                       identidades=identidades)
        arquivo = nome + "\\" + _NOME
        h = pilha.enter_context(win.abrir(arquivo, diretorio=False))
        trava = win.identidade(h, diretorio=False)
        if trava[0] != volume:
            raise ErroTravaAtualizacao("volume")
        if win.nome(h) != arquivo:
            raise ErroTravaAtualizacao("nome_final")
        win.validar_acl(h, sid, diretorio=False)
        yield win, nome, sid, volume, identidades[-1], trava[1]


@contextmanager
def adquirir_cadeia(pasta):
    """Interface B2A preservada; nome utilizavel apenas durante o contexto."""
    with _cadeia(pasta) as (_, nome, *_):
        yield nome
