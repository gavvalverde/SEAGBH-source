"""#160 A: verificacao experimental de snapshot TUF; nunca instala."""
from ctypes import (Structure, POINTER, c_uint32 as D, c_int32 as B,
                    c_void_p as P, c_char_p, c_wchar_p, c_uint16, c_ubyte,
                    sizeof, byref, pointer, string_at)
from contextlib import contextmanager
from pathlib import PureWindowsPath
import re
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from . import atualizacao_trava as trava
from .atualizacao_autenticidade import (AlvoCandidato, CandidatoBaixadoTUF,
    EscopoAtualizacao, PisoAtualizacao, avaliar_contrato, _digest, _inteiro,
    _adquirir_tuf, _transporte_https, PoliticaDistribuicaoTUF)
from .atualizacao_armazenamento import IdentidadeArmazenamento


class ErroAssinaturaAtualizacao(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PoliticaPublicador:
    """Pins SHA-256 do DER integral de certificados, de autoridade independente."""
    escopo: EscopoAtualizacao
    certificados: tuple[str, ...]

    def __post_init__(self):
        if (type(self.escopo) is not EscopoAtualizacao or self.escopo.plataforma != "windows"
                or type(self.certificados) is not tuple or not 1 <= len(self.certificados) <= 8
                or not all(_digest(d) for d in self.certificados)
                or len(set(self.certificados)) != len(self.certificados)):
            raise ErroAssinaturaAtualizacao("politica_publicador")


@dataclass(frozen=True, slots=True)
class SnapshotVerificado:
    alvo: AlvoCandidato
    sha256_cache: str
    sha256_certificado: str
    id_diretorio: int
    id_arquivo: int


class _GUID(Structure):
    _fields_ = [("a", D), ("b", c_uint16), ("c", c_uint16), ("d", c_ubyte * 8)]


class _File(Structure):
    _fields_ = [("size", D), ("path", c_wchar_p), ("handle", P), ("subject", P)]


class _Settings(Structure):
    _fields_ = [("size", D), ("index", D), ("flags", D), ("secondary", D),
                ("verified", D), ("crypto", P)]


class _Trust(Structure):
    _fields_ = [("size", D), ("callback", P), ("sip", P), ("ui", D),
                ("revocation", D), ("choice", D), ("file", POINTER(_File)),
                ("action", D), ("state", P), ("url", P), ("flags", D),
                ("context", D), ("settings", POINTER(_Settings))]


class _Blob(Structure):
    _fields_ = [("size", D), ("data", P)]


class _Algorithm(Structure):
    _fields_ = [("oid", c_char_p), ("params", _Blob)]


class _Indirect(Structure):
    _fields_ = [("attribute", _Algorithm), ("algorithm", _Algorithm), ("digest", _Blob)]


class _Sip(Structure):
    _fields_ = [("size", D), ("subject", _GUID), ("sip", P), ("cat", P),
                ("info", P), ("catinfo", P), ("indirect", POINTER(_Indirect))]


class _Provider(Structure):
    # Prefixo do CRYPT_PROVIDER_DATA ate pPDSip (Windows SDK).
    _fields_ = [("size", D), ("trust", P), ("opened", B), ("window", P),
                ("guid", P), ("prov", P), ("error", D), ("reg_security", D),
                ("reg_policy", D), ("functions", P), ("step_count", D),
                ("step_errors", P), ("store_count", D), ("stores", P),
                ("encoding", D), ("message", P), ("signers", D), ("signer_array", P),
                ("private_count", D), ("private_data", P), ("choice", D),
                ("sip", POINTER(_Sip))]


class _SignerInfo(Structure):
    _fields_ = [("version", D), ("issuer", _Blob), ("serial", _Blob), ("hash", _Algorithm)]


class _Chain(Structure):
    _fields_ = [("size", D), ("error", D), ("info", D)]


class _Signer(Structure):
    _fields_ = [("size", D), ("time_low", D), ("time_high", D), ("cert_count", D),
                ("certs", P), ("kind", D), ("info", POINTER(_SignerInfo)),
                ("error", D), ("counter_count", D), ("counters", P),
                ("chain", POINTER(_Chain))]


class _Cert(Structure):
    _fields_ = [("encoding", D), ("data", P), ("size", D), ("info", P), ("store", P)]


class _ProviderCert(Structure):
    _fields_ = [("size", D), ("cert", POINTER(_Cert))]


class _Usage(Structure):
    _fields_ = [("count", D), ("oids", POINTER(c_char_p))]


_SHA256 = b"2.16.840.1.101.3.4.2.1"
_PE = b"1.3.6.1.4.1.311.2.1.15"
_CODE = b"1.3.6.1.5.5.7.3.3"
_TIMESTAMP = b"1.3.6.1.5.5.7.3.8"


class _WinTrust:
    def __init__(self):
        from ctypes import WinDLL
        w = WinDLL("wintrust.dll", winmode=0x800)
        c = WinDLL("crypt32.dll", winmode=0x800)

        def api(dll, name, result, *args):
            f = getattr(dll, name)
            f.restype, f.argtypes = result, args
            return f

        self.verify = api(w, "WinVerifyTrust", B, P, POINTER(_GUID), POINTER(_Trust))
        self.provider = api(w, "WTHelperProvDataFromStateData", POINTER(_Provider), P)
        self.signer = api(w, "WTHelperGetProvSignerFromChain", POINTER(_Signer),
                          POINTER(_Provider), D, B, D)
        self.cert = api(w, "WTHelperGetProvCertFromChain", POINTER(_ProviderCert), POINTER(_Signer), D)
        self.eku = api(c, "CertGetEnhancedKeyUsage", B, POINTER(_Cert), D, P, POINTER(D))

    def _certificado(self, signer, oid):
        if not signer:
            raise ErroAssinaturaAtualizacao("signatario")
        s = signer.contents
        if (s.size < sizeof(_Signer) or s.error or not s.info or s.info.contents.hash.oid != _SHA256
                or not s.chain or s.chain.contents.size < sizeof(_Chain) or s.chain.contents.error
                or not s.cert_count):
            raise ErroAssinaturaAtualizacao("cadeia_assinatura")
        p = self.cert(signer, 0)
        if not p or p.contents.size < sizeof(_ProviderCert) or not p.contents.cert:
            raise ErroAssinaturaAtualizacao("certificado")
        cert = p.contents.cert
        size = D()
        if not self.eku(cert, 2, None, byref(size)) or not sizeof(_Usage) <= size.value <= 65536:
            raise ErroAssinaturaAtualizacao("eku")
        from ctypes import create_string_buffer, cast
        buf = create_string_buffer(size.value)
        if not self.eku(cert, 2, buf, byref(size)):
            raise ErroAssinaturaAtualizacao("eku")
        usage = cast(buf, POINTER(_Usage)).contents
        if not 1 <= usage.count <= 64 or not usage.oids or oid not in usage.oids[:usage.count]:
            raise ErroAssinaturaAtualizacao("eku")
        v = cert.contents
        if not v.data or not 0 < v.size <= 65536:
            raise ErroAssinaturaAtualizacao("certificado")
        return sha256(string_at(v.data, v.size)).hexdigest()

    def consultar(self, nome, handle):
        # Offline: revogacao de cadeia exceto raiz, cache somente, sem UI,
        # validade limitada a vida do certificado, MOTW e sem MD2/MD4.
        guid = _GUID.from_buffer_copy(UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
        arquivo = _File(sizeof(_File), nome, handle, None)
        cfg = _Settings(sizeof(_Settings), 0, 3, 0xffffffff, 0xffffffff, None)
        data = _Trust()
        data.size, data.ui, data.revocation, data.choice = sizeof(_Trust), 2, 1, 1
        data.file, data.action = pointer(arquivo), 1
        data.flags, data.context, data.settings = 0x7880, 1, pointer(cfg)
        try:
            if self.verify(P(-1), byref(guid), byref(data)) != 0:
                raise ErroAssinaturaAtualizacao("winverifytrust")
            if not data.state or cfg.secondary != 0 or cfg.verified != 0:
                raise ErroAssinaturaAtualizacao("assinatura_unica")
            provider = self.provider(data.state)
            if not provider or provider.contents.size < sizeof(_Provider):
                raise ErroAssinaturaAtualizacao("estado_wintrust")
            p = provider.contents
            if p.error or p.signers != 1 or not p.sip or p.sip.contents.size < sizeof(_Sip):
                raise ErroAssinaturaAtualizacao("estado_wintrust")
            ind = p.sip.contents.indirect
            if (not ind or ind.contents.attribute.oid != _PE or ind.contents.algorithm.oid != _SHA256
                    or ind.contents.digest.size != 32 or not ind.contents.digest.data):
                raise ErroAssinaturaAtualizacao("digest_authenticode")
            signer = self.signer(provider, 0, False, 0)
            digest = self._certificado(signer, _CODE)
            if signer.contents.counter_count != 1 or not (signer.contents.time_low or signer.contents.time_high):
                raise ErroAssinaturaAtualizacao("timestamp")
            counter = self.signer(provider, 0, True, 0)
            if not counter or counter.contents.kind != 0x10:
                raise ErroAssinaturaAtualizacao("timestamp")
            self._certificado(counter, _TIMESTAMP)
            return digest
        finally:
            data.action = 2
            if self.verify(P(-1), byref(guid), byref(data)) != 0:
                raise ErroAssinaturaAtualizacao("fechamento_wintrust")


def _contexto(pasta, baixado, identidade, piso, caminho, politica, sha256_cache_esperado):
    if (type(baixado) is not CandidatoBaixadoTUF or type(baixado.alvo) is not AlvoCandidato
            or type(identidade) is not IdentidadeArmazenamento or type(piso) is not PisoAtualizacao
            or type(politica) is not PoliticaPublicador or politica.escopo != piso.escopo
            or not _digest(sha256_cache_esperado) or baixado.sha256_cache != sha256_cache_esperado):
        raise ErroAssinaturaAtualizacao("contexto_snapshot")
    a = baixado.alvo
    e = piso.escopo
    if a.escopo != e or avaliar_contrato(escopo=e, piso=piso, caminho_esperado=caminho,
            caminho=a.caminho, comprimento=a.comprimento, sha256=a.sha256,
            custom=dict(produto=e.produto, canal=e.canal, plataforma=e.plataforma,
                        arquitetura=e.arquitetura, sequencia=a.sequencia)) != a:
        raise ErroAssinaturaAtualizacao("contexto_snapshot")
    parte = "candidato-" + str(a.sequencia)
    trava._caminho(pasta)  # a cadeia resolve o caminho DOS para a identidade inscrita
    esperado = identidade.nome + "\\" + parte + "\\alvo.bin"
    if type(baixado.arquivo) is not str or baixado.arquivo != esperado:
        raise ErroAssinaturaAtualizacao("caminho_snapshot")
    return parte


def _conferir_cadeia(cadeia, identidade):
    if cadeia[1:] != (identidade.nome, identidade.sid, identidade.volume,
                      identidade.diretorio, identidade.trava):
        raise ErroAssinaturaAtualizacao("identidade_snapshot")


def _conferir_objeto(win, obj, nome, sid, volume, *, diretorio):
    v, i = win.identidade(obj, diretorio=diretorio, vazio=False)
    if v != volume or win.nome(obj) != nome or not _inteiro(i, 1, 2**64-1):
        raise ErroAssinaturaAtualizacao("identidade_snapshot")
    win.validar_acl(obj, sid, diretorio=diretorio)
    return i


@contextmanager
def _destino_protegido(cadeia, identidade, destino):
    _conferir_cadeia(cadeia, identidade)
    win, nome, sid, volume, id_dir, id_lock = cadeia
    p = PureWindowsPath(destino)
    if (str(p.parent) != nome or str(p) != str(destino)
            or re.fullmatch(r"candidato-[1-9][0-9]{0,18}", p.name) is None):
        raise ErroAssinaturaAtualizacao("caminho_snapshot")
    n = str(p)
    win.criar_diretorio_exclusivo(n, sid)
    with win.abrir(n, diretorio=True, estabilizar=True) as d:
        i = _conferir_objeto(win, d, n, sid, volume, diretorio=True)
        if i in (id_dir, id_lock, identidade.diario):
            raise ErroAssinaturaAtualizacao("identidade_snapshot")
        yield  # download TUF no nome GUID, sob a mesma cadeia e diretorio retido
        f = n + "\\alvo.bin"
        with win.abrir(f, diretorio=False, somente_leitura=True) as h:
            j = _conferir_objeto(win, h, f, sid, volume, diretorio=False)
            if (j in (id_dir, id_lock, identidade.diario, i)
                    or i != _conferir_objeto(win, d, n, sid, volume, diretorio=True)):
                raise ErroAssinaturaAtualizacao("identidade_snapshot")


def adquirir_tuf_protegido(pasta, *, identidade_esperada, politica, raiz_inicial,
                          escopo, piso, caminho, sha256_cache_esperado, confirmar_cache):
    """Aquisicao experimental NTFS sob trava, com diretorio candidato explicito.

    Cache/temporarios ainda dependem de workspace privado e autoridade externa;
    nao autentica identidade inscrita, nao instala e nao permite fallback.
    """
    if (type(identidade_esperada) is not IdentidadeArmazenamento
            or type(politica) is not PoliticaDistribuicaoTUF
            or type(escopo) is not EscopoAtualizacao or escopo.plataforma != "windows"):
        raise ErroAssinaturaAtualizacao("contexto_snapshot")
    with trava._cadeia(pasta) as cadeia:
        _conferir_cadeia(cadeia, identidade_esperada)
        nome = cadeia[1]
        return _adquirir_tuf(nome, politica=politica, raiz_inicial=raiz_inicial,
                            escopo=escopo, piso=piso, caminho=caminho,
                            sha256_cache_esperado=sha256_cache_esperado,
                            confirmar_cache=confirmar_cache,
                            transporte=_transporte_https(politica, nome),
                            preparar_destino=lambda d: _destino_protegido(cadeia, identidade_esperada, d))


def _verificar(cadeia, baixado, identidade, politica, parte, consultar):
    win, nome, sid, volume, id_dir, id_lock = cadeia
    _conferir_cadeia(cadeia, identidade)
    diretorio = nome + "\\" + parte
    arquivo = diretorio + "\\alvo.bin"
    def conferir(obj, n, diretorio):
        return _conferir_objeto(win, obj, n, sid, volume, diretorio=diretorio)

    with win.abrir(diretorio, diretorio=True, estabilizar=True) as d:
        id_snapshot = conferir(d, diretorio, True)
        with win.abrir(arquivo, diretorio=False, somente_leitura=True) as h:
            ids = id_snapshot, conferir(h, arquivo, False)
            if len({id_dir, id_lock, identidade.diario, *ids}) != 5:
                raise ErroAssinaturaAtualizacao("identidade_snapshot")
            def bytes_validos():
                a = baixado.alvo
                if win.hash_sha256(h, a.comprimento) != a.sha256:
                    raise ErroAssinaturaAtualizacao("bytes_snapshot")
            bytes_validos()
            digest = consultar(arquivo, h)
            if not _digest(digest) or digest not in politica.certificados:
                raise ErroAssinaturaAtualizacao("publicador")
            bytes_validos()
            if ids != (conferir(d, diretorio, True), conferir(h, arquivo, False)):
                raise ErroAssinaturaAtualizacao("identidade_snapshot")
            return SnapshotVerificado(baixado.alvo, baixado.sha256_cache, digest, *ids)


def verificar_snapshot(pasta, *, baixado, identidade_esperada, piso, caminho, politica,
                       sha256_cache_esperado):
    """Diagnostico sob cadeia retida, nao autoriza instalar apos fechamento.

    Chamador confiavel fornece resultado TUF autentico, piso, identidade,
    recibo e politica de publicador independentes. Nao prova a autoridade,
    frescor do cache ou ausencia de rollback coordenado; sem fallback.
    """
    parte = _contexto(pasta, baixado, identidade_esperada, piso, caminho,
                      politica, sha256_cache_esperado)
    with trava._cadeia(pasta) as cadeia:
        return _verificar(cadeia, baixado, identidade_esperada, politica, parte, _WinTrust().consultar)
