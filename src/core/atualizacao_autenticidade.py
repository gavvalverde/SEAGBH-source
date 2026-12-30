"""K70-U2: contrato de alvo e aquisicao TUF experimental, sem instalacao."""
from dataclasses import dataclass
import re

_MAX_ARQUIVO = 1024 * 1024 * 1024
_MAX_SEQUENCIA = 2**63 - 1
_CAMPOS = frozenset({"produto", "canal", "plataforma", "arquitetura", "sequencia"})


class ErroContratoAtualizacao(ValueError):
    """Códigos estáveis, sem valores recebidos na mensagem."""


def _inteiro(valor, minimo, maximo):
    return type(valor) is int and minimo <= valor <= maximo


def _identificador(valor):
    return type(valor) is str and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", valor) is not None


def _caminho_alvo(valor):
    # Identidade lógica TUF; não é um caminho de instalação ou URL.
    return (type(valor) is str and 1 <= len(valor) <= 240
            and all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", parte)
                    and not parte.endswith(".") for parte in valor.split("/")))


@dataclass(frozen=True, slots=True)
class EscopoAtualizacao:
    produto: str
    canal: str
    plataforma: str
    arquitetura: str

    def __post_init__(self):
        if not all(_identificador(v) for v in (
                self.produto, self.canal, self.plataforma, self.arquitetura)):
            raise ErroContratoAtualizacao("escopo_local")


@dataclass(frozen=True, slots=True)
class PisoAtualizacao:
    escopo: EscopoAtualizacao
    sequencia: int

    def __post_init__(self):
        if (type(self.escopo) is not EscopoAtualizacao
                or not _inteiro(self.sequencia, 0, _MAX_SEQUENCIA)):
            raise ErroContratoAtualizacao("estado_local")


@dataclass(frozen=True, slots=True)
class AlvoCandidato:
    """Descrição de um alvo compatível; não representa prova de autenticidade."""

    escopo: EscopoAtualizacao
    caminho: str
    sequencia: int
    comprimento: int
    sha256: str


def avaliar_contrato(*, escopo: EscopoAtualizacao, caminho_esperado: str,
                     piso: PisoAtualizacao, caminho: str, comprimento: int,
                     sha256: str, custom: dict) -> AlvoCandidato:
    """Avalia campos de um alvo, sem I/O e sem modificar o piso.

    A futura integração deve obter os campos da mesma entrada TUF autenticada
    e o piso de armazenamento protegido. Esta função não verifica assinaturas,
    validade temporal, estado TUF, bytes ou Authenticode e não autoriza execução.
    """
    if type(escopo) is not EscopoAtualizacao or not _caminho_alvo(caminho_esperado):
        raise ErroContratoAtualizacao("escopo_local")
    if type(piso) is not PisoAtualizacao or piso.escopo != escopo:
        raise ErroContratoAtualizacao("estado_local")
    if not _caminho_alvo(caminho) or caminho != caminho_esperado:
        raise ErroContratoAtualizacao("alvo")
    if (not _inteiro(comprimento, 1, _MAX_ARQUIVO) or type(sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", sha256) is None):
        raise ErroContratoAtualizacao("integridade")
    if type(custom) is not dict or custom.keys() != _CAMPOS:
        raise ErroContratoAtualizacao("metadados")
    for campo in ("produto", "canal", "plataforma", "arquitetura"):
        valor = custom[campo]
        if not _identificador(valor) or valor != getattr(escopo, campo):
            raise ErroContratoAtualizacao("escopo")
    sequencia = custom["sequencia"]
    if not _inteiro(sequencia, 1, _MAX_SEQUENCIA):
        raise ErroContratoAtualizacao("sequencia")
    if sequencia <= piso.sequencia:
        raise ErroContratoAtualizacao("replay_ou_downgrade")
    return AlvoCandidato(escopo, caminho, sequencia, comprimento, sha256)


# Aquisicao experimental: APIs publicas do python-tuf; dependencia tardia.
# O workspace e o recibo do cache sao responsabilidade de autoridade confiavel.
@dataclass(frozen=True, slots=True)
class PoliticaDistribuicaoTUF:
    metadados: str
    alvos: str
    sha256_raiz: str

    def __post_init__(self):
        for base in (self.metadados, self.alvos):
            if (type(base) is not str or len(base) > 512
                    or re.fullmatch(r"https://[a-z0-9.-]+/(?:[a-zA-Z0-9][a-zA-Z0-9._-]*/)*", base) is None):
                raise ErroContratoAtualizacao("origem_tuf")
            host, _, caminho = base[8:].partition("/")
            if (any(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p) is None
                    for p in host.split(".")) or any(p.endswith(".") for p in caminho.split("/"))):
                raise ErroContratoAtualizacao("origem_tuf")
        if (self.metadados.startswith(self.alvos) or self.alvos.startswith(self.metadados)
                or not _digest(self.sha256_raiz)):
            raise ErroContratoAtualizacao("politica_tuf")


@dataclass(frozen=True, slots=True)
class CandidatoBaixadoTUF:
    """Resultado descritivo da aquisicao; nao e permissao de instalacao."""
    alvo: AlvoCandidato
    arquivo: str
    sha256_cache: str


def _digest(valor):
    return type(valor) is str and re.fullmatch(r"[0-9a-f]{64}", valor) is not None


def _url_tuf(politica, url):
    if type(url) is str and len(url) <= 1024:
        for base, limite in ((politica.metadados, 5_000_000), (politica.alvos, _MAX_ARQUIVO)):
            if url.startswith(base):
                partes = url[len(base):].split("/")
                if all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,255}", p)
                       and not p.endswith(".") for p in partes):
                    return limite
    raise ErroContratoAtualizacao("url_tuf")


def _transporte_https(politica, pasta):
    from contextlib import contextmanager
    from http.client import HTTPException
    import ssl
    import tempfile
    from time import monotonic
    from urllib.error import HTTPError
    from urllib.request import (build_opener, HTTPRedirectHandler, HTTPSHandler,
                                ProxyHandler, Request)
    from tuf.api import exceptions
    from tuf.ngclient.fetcher import FetcherInterface

    class SemRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    tls = ssl.create_default_context()
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    opener = build_opener(ProxyHandler({}), SemRedirect(), HTTPSHandler(context=tls))

    class TransporteHTTPS(FetcherInterface):
        def _fetch(self, url):
            limite = _url_tuf(politica, url)
            fim = monotonic() + 180
            try:
                req = Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "Equipalvo-TUF/1"})
                with opener.open(req, timeout=15) as resposta:
                    if resposta.status != 200 or resposta.geturl() != url:
                        raise exceptions.DownloadError("resposta_tuf")
                    codificacoes = resposta.headers.get_all("Content-Encoding", [])
                    comprimentos = resposta.headers.get_all("Content-Length", [])
                    transferencias = resposta.headers.get_all("Transfer-Encoding", [])
                    if (codificacoes not in ([], ["identity"]) or len(comprimentos) > 1
                            or transferencias not in ([], ["chunked"]) or (transferencias and comprimentos)
                            or (comprimentos and re.fullmatch(r"[0-9]{1,10}", comprimentos[0]) is None)):
                        raise exceptions.DownloadError("cabecalho_tuf")
                    esperado = int(comprimentos[0]) if comprimentos else None
                    if esperado is not None and esperado > limite:
                        raise exceptions.DownloadLengthMismatchError("limite_tuf")
                    total = 0
                    while True:
                        if monotonic() >= fim:
                            raise exceptions.DownloadError("prazo_tuf")
                        bloco = resposta.read1(65536)
                        if monotonic() >= fim:
                            raise exceptions.DownloadError("prazo_tuf")
                        if not bloco:
                            break
                        total += len(bloco)
                        if total > limite or (esperado is not None and total > esperado):
                            raise exceptions.DownloadLengthMismatchError("limite_tuf")
                        yield bloco
                    if esperado is not None and total != esperado:
                        raise exceptions.DownloadLengthMismatchError("comprimento_tuf")
            except HTTPError as erro:
                codigo = erro.code
                erro.close()
                # Somente 404 representa ausencia. 403/redirect nao encerram rotacao.
                if codigo == 404:
                    raise exceptions.DownloadHTTPError("objeto_tuf_ausente", 404) from None
                raise exceptions.DownloadError("http_tuf") from None
            except (OSError, HTTPException, ValueError):
                raise exceptions.DownloadError("transporte_tuf") from None

        @contextmanager
        def download_file(self, url, max_length):
            limite = _url_tuf(politica, url)
            if not _inteiro(max_length, 1, limite):
                raise exceptions.DownloadLengthMismatchError("limite_tuf")
            # A biblioteca ainda verifica assinatura, comprimento e todos os hashes.
            # Temporarios ficam no workspace indicado, nao em TEMP global.
            with tempfile.TemporaryFile(dir=pasta) as arquivo:
                blocos = self._fetch(url)
                try:
                    total = 0
                    for bloco in blocos:
                        total += len(bloco)
                        if total > max_length:
                            raise exceptions.DownloadLengthMismatchError("limite_tuf")
                        arquivo.write(bloco)
                    arquivo.seek(0)
                    yield arquivo
                finally:
                    blocos.close()

    return TransporteHTTPS()


def _diretorio_tuf(pasta):
    import stat
    s = pasta.lstat()
    if (not stat.S_ISDIR(s.st_mode)
            or getattr(s, "st_file_attributes", 0) & 0x400):
        raise ErroContratoAtualizacao("diretorio_tuf")


def _arquivo_cache(pasta, limite, links=1):
    from hashlib import sha256
    import stat
    s = pasta.lstat()
    if (not stat.S_ISREG(s.st_mode) or s.st_nlink != links
            or getattr(s, "st_file_attributes", 0) & 0x400
            or not 0 < s.st_size <= limite):
        raise ErroContratoAtualizacao("objeto_cache_tuf")
    with pasta.open("rb") as f:
        dados = f.read(limite + 1)
    if len(dados) != s.st_size:
        raise ErroContratoAtualizacao("objeto_cache_tuf")
    return len(dados), sha256(dados).hexdigest()


def _recibo_cache_tuf(cache, versao_raiz, politica, escopo, caminho):
    """Inventario estrito de quatro papeis, sem confiar no alias root.json.

    Assume workspace privado/exclusivo, sem escritores da mesma autoridade.
    A excecao de link vale exclusivamente para o alias criado pelo python-tuf.
    """
    from hashlib import sha256
    import json
    import os
    import stat
    _diretorio_tuf(cache)
    limites = {"timestamp.json": 16384, "snapshot.json": 2_000_000, "targets.json": 5_000_000}
    if {p.name for p in cache.iterdir()} != {*limites, "root_history", "root.json"}:
        raise ErroContratoAtualizacao("inventario_cache_tuf")
    historico = cache / "root_history"
    _diretorio_tuf(historico)
    raizes = []
    for p in historico.iterdir():
        if re.fullmatch(r"[1-9][0-9]{0,18}\.root\.json", p.name) is None or len(raizes) >= 256:
            raise ErroContratoAtualizacao("inventario_cache_tuf")
        raizes.append((int(p.name.split(".")[0]), p))
    raizes.sort()
    if not raizes or any(v != versao_raiz + i for i, (v, _) in enumerate(raizes)):
        raise ErroContratoAtualizacao("historico_raiz_tuf")
    ultimo = raizes[-1][1]
    alias = cache / "root.json"
    s = alias.lstat()
    if stat.S_ISLNK(s.st_mode):
        if os.readlink(alias).replace("\\", "/") != "root_history/" + ultimo.name:
            raise ErroContratoAtualizacao("alias_raiz_tuf")
        links = 1
    elif (stat.S_ISREG(s.st_mode) and not getattr(s, "st_file_attributes", 0) & 0x400
          and s.st_nlink == 2 and os.path.samefile(alias, ultimo)):
        links = 2
    else:
        raise ErroContratoAtualizacao("alias_raiz_tuf")
    inventario = []
    for i, (_, p) in enumerate(raizes):
        tamanho, digest = _arquivo_cache(p, 512000, links if p == ultimo else 1)
        if i == 0 and digest != politica.sha256_raiz:
            raise ErroContratoAtualizacao("raiz_inicial_tuf")
        inventario.append(["root_history/" + p.name, tamanho, digest])
    for nome, limite in sorted(limites.items()):
        inventario.append([nome, *_arquivo_cache(cache / nome, limite)])
    contexto = [politica.metadados, politica.alvos, politica.sha256_raiz,
                escopo.produto, escopo.canal, escopo.plataforma, escopo.arquitetura, caminho]
    canonico = json.dumps([contexto, inventario], separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return sha256(b"equipalvo:cache-tuf:v1\n" + canonico).hexdigest()


def _politica_raiz_tuf(raiz):
    from tuf.api.metadata import Root
    if (type(raiz) is not Root or not raiz.consistent_snapshot
            or not _inteiro(raiz.version, 1, 2**63 - 1)
            or set(raiz.roles) != {"root", "targets", "snapshot", "timestamp"}
            or raiz.roles["root"].threshold < 2):
        raise ErroContratoAtualizacao("politica_raiz_tuf")
    usadas = set()
    for papel in raiz.roles.values():
        ids = set(papel.keyids)
        if (not _inteiro(papel.threshold, 1, len(ids)) or ids & usadas
                or not ids <= raiz.keys.keys()):
            raise ErroContratoAtualizacao("politica_raiz_tuf")
        usadas.update(ids)


from contextlib import contextmanager


@contextmanager
def _destino_novo(destino):
    destino.mkdir(mode=0o700)  # somente laboratorio; nunca reutiliza existente
    yield


def _adquirir_tuf(pasta, *, politica, raiz_inicial, escopo, piso, caminho,
                  sha256_cache_esperado, confirmar_cache, transporte, preparar_destino=_destino_novo):
    from hashlib import sha256
    from pathlib import Path
    import stat
    from tuf.api.metadata import Metadata
    from tuf.ngclient import Updater, UpdaterConfig
    if (type(politica) is not PoliticaDistribuicaoTUF or type(raiz_inicial) is not bytes
            or not 0 < len(raiz_inicial) <= 512000 or sha256(raiz_inicial).hexdigest() != politica.sha256_raiz
            or type(escopo) is not EscopoAtualizacao or type(piso) is not PisoAtualizacao
            or piso.escopo != escopo or not _caminho_alvo(caminho) or not callable(confirmar_cache)
            or not callable(preparar_destino)
            or (sha256_cache_esperado is not None and not _digest(sha256_cache_esperado))):
        raise ErroContratoAtualizacao("contexto_tuf")
    pasta = Path(pasta)
    if not pasta.is_absolute():
        raise ErroContratoAtualizacao("diretorio_tuf")
    _diretorio_tuf(pasta)
    raiz = Metadata.from_bytes(raiz_inicial).signed
    _politica_raiz_tuf(raiz)
    cache = pasta / "tuf-cache"
    if sha256_cache_esperado is None:
        cache.mkdir(mode=0o700)  # bootstrap explicito, nunca reutiliza existente
    elif _recibo_cache_tuf(cache, raiz.version, politica, escopo, caminho) != sha256_cache_esperado:
        raise ErroContratoAtualizacao("recibo_cache_tuf")
    cliente = Updater(str(cache), politica.metadados, target_base_url=politica.alvos,
                       fetcher=transporte, config=UpdaterConfig(max_delegations=0, max_root_rotations=256),
                       bootstrap=raiz_inicial)
    cliente.refresh()
    novo = _recibo_cache_tuf(cache, raiz.version, politica, escopo, caminho)
    # Cada raiz do historico processado pelo Updater deve manter a politica.
    for p in (cache / "root_history").iterdir():
        _politica_raiz_tuf(Metadata.from_file(str(p)).signed)
    # A autoridade deve confirmar de forma duravel e independente, sob exclusao.
    # Falha nao restaura cache anterior; recibo divergente impede nova sessao.
    if confirmar_cache(sha256_cache_esperado, novo) is not True:
        raise ErroContratoAtualizacao("confirmacao_cache_tuf")
    if _recibo_cache_tuf(cache, raiz.version, politica, escopo, caminho) != novo:
        raise ErroContratoAtualizacao("recibo_cache_tuf")
    alvo = cliente.get_targetinfo(caminho)
    if alvo is None:
        raise ErroContratoAtualizacao("alvo_ausente")
    if (type(alvo.hashes) is not dict or not set(alvo.hashes) <= {"sha256", "sha512"}
            or any(type(v) is not str or re.fullmatch(r"[0-9a-f]{%d}" % (64 if k == "sha256" else 128), v) is None
                   for k, v in alvo.hashes.items())):
        raise ErroContratoAtualizacao("hash_tuf")
    candidato = avaliar_contrato(escopo=escopo, caminho_esperado=caminho, piso=piso,
                                 caminho=alvo.path, comprimento=alvo.length,
                                 sha256=alvo.hashes.get("sha256"), custom=alvo.custom)
    destino = pasta / ("candidato-" + str(candidato.sequencia))
    with preparar_destino(destino):
        arquivo = destino / "alvo.bin"
        cliente.download_target(alvo, filepath=str(arquivo))
        # O cliente TUF verificou o download; revalidar os bytes efetivamente gravados.
        s = arquivo.lstat()
        if (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1
                or getattr(s, "st_file_attributes", 0) & 0x400 or s.st_size != candidato.comprimento):
            raise ErroContratoAtualizacao("objeto_alvo_tuf")
        with arquivo.open("rb") as f:
            alvo.verify_length_and_hashes(f)
        if _recibo_cache_tuf(cache, raiz.version, politica, escopo, caminho) != novo:
            raise ErroContratoAtualizacao("recibo_cache_tuf")
        return CandidatoBaixadoTUF(candidato, str(arquivo), novo)


def adquirir_tuf(pasta, *, politica, raiz_inicial, escopo, piso, caminho,
                 sha256_cache_esperado, confirmar_cache):
    """Aquisicao experimental via HTTPS e TUF, sem fallback legado.

    O chamador confiavel deve manter workspace privado e exclusivo durante toda
    a operacao, raiz/politica independentes do manifesto e recibo externo CAS.
    None significa inscricao inicial explicita, nao cache perdido. Falhas
    preservam residuos. Nao certifica ACL/NTFS, tempo, Authenticode, autoridade
    do callback, durabilidade do cache ou a identidade futura do arquivo.
    Nenhum chamador operacional deve instalar com este resultado.
    """
    if type(politica) is not PoliticaDistribuicaoTUF:
        raise ErroContratoAtualizacao("politica_tuf")
    return _adquirir_tuf(pasta, politica=politica, raiz_inicial=raiz_inicial,
                        escopo=escopo, piso=piso, caminho=caminho,
                        sha256_cache_esperado=sha256_cache_esperado, confirmar_cache=confirmar_cache,
                        transporte=_transporte_https(politica, pasta))
