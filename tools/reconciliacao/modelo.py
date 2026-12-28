"""Regras puras da reconciliação SEG-01B.1, restritas a dados de laboratório."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
import hashlib
import json
import re

ESTADOS = ("elegivel", "revogado", "excluido", "duplicado", "conflito",
           "dados_insuficientes", "pendente")
MOTIVOS = ("confirmacao_exata", "revogacao_conhecida", "exclusao_conhecida",
           "multiplicidade", "fatos_divergentes", "origem_ausente", "estado_remoto_indisponivel",
           "prazo_vencido", "fatos_incompletos", "confirmacao_ausente",
           "confirmacao_desatualizada", "retido")
_ID = re.compile(r"lab-[a-z0-9-]{1,64}")
_PLANOS = {"mensal", "trimestral", "semestral", "anual", "vitalicio"}
_CAMPOS_LOCAL = {"id", "cliente", "plano", "expira", "emissao", "chave", "status"}
_MAX_ITENS = 2000
_MAX_NUMERO = 2**53 - 1
_MAX_TEMPO = 4_102_444_799  # Fim de 2099 no perfil de laboratório.
IDADE_MAXIMA = 24 * 60 * 60


class ErroReconciliacao(ValueError):
    """Códigos constantes para uso em fronteiras que escrevem relatórios."""


def exigir(condicao, codigo):
    if not condicao:
        raise ErroReconciliacao(codigo)


def digest(valor):
    dados = json.dumps(valor, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                       allow_nan=False).encode("ascii")
    return hashlib.sha256(dados).hexdigest()


def _sintetico(valor, *, vazio=False):
    return isinstance(valor, str) and (bool(_ID.fullmatch(valor)) or vazio and valor == "")


def _inteiro(valor, minimo, maximo):
    return type(valor) is int and minimo <= valor <= maximo


def _data(valor):
    try:
        return date.fromisoformat(valor).isoformat() == valor
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True, repr=False)
class RegistroRemoto:
    id: str
    cliente: str
    plano: str
    expira: str
    instalacao: str
    estado: str  # ativa, revogada, excluida


@dataclass(frozen=True, repr=False)
class SnapshotRemoto:
    revisao: int
    observado_em: int
    registros: tuple[RegistroRemoto, ...]
    # Depende do chamador de laboratório. Nunca deve ser lido de um registro remoto.
    autenticado_na_simulacao: bool = False


@dataclass(frozen=True, repr=False)
class ConfirmacaoSimulada:
    id: str
    revisao_lote: int
    evidencia_sha256: str
    decisao: str  # aprovar ou reter


@dataclass(frozen=True, repr=False)
class Caso:
    id: str
    locais: tuple[tuple[str, dict], ...]
    remotos: tuple[RegistroRemoto, ...]
    evidencia_sha256: str


@dataclass(frozen=True, repr=False)
class Evidencia:
    revisao: int
    agora: int
    snapshot: SnapshotRemoto
    hash_remoto: str
    hash_lote: str
    casos: tuple[Caso, ...]


def _validar_local(local):
    exigir(isinstance(local, dict) and set(local) <= _CAMPOS_LOCAL and
           all(isinstance(v, str) and len(v) <= 128 for v in local.values()), "historico_invalido")
    exigir(_sintetico(local.get("id")) and _sintetico(local.get("cliente"), vazio=True) and
           _sintetico(local.get("chave"), vazio=True), "historico_fora_do_laboratorio")
    exigir(local.get("plano", "") in _PLANOS | {""} and
           local.get("status", "ativa") in ("ativa", "revogada") and
           all(local.get(n, "") == "" or _data(local.get(n)) for n in ("expira", "emissao")),
           "historico_invalido")


def validar_historicos_sinteticos(*origens):
    """Checa a fronteira antes de entregar bytes ao importador privado."""
    def sem_duplicatas(pares):
        objeto = dict(pares)
        exigir(len(objeto) == len(pares), "historico_invalido")
        return objeto

    for origem in origens:
        exigir(isinstance(origem, bytes) and len(origem) <= 1024 * 1024, "limite_laboratorio")
        try:
            registros = json.loads(origem.decode("utf-8-sig"), object_pairs_hook=sem_duplicatas)
        except ErroReconciliacao:
            raise
        except (ValueError, RecursionError):
            raise ErroReconciliacao("historico_invalido") from None
        exigir(isinstance(registros, list) and len(registros) <= _MAX_ITENS, "historico_invalido")
        for item in registros:
            _validar_local(item)


def construir_evidencia(ativos, excluidos, snapshot: SnapshotRemoto, *, revisao_lote: int, agora: int):
    exigir(_inteiro(revisao_lote, 1, _MAX_NUMERO) and _inteiro(agora, 1, _MAX_TEMPO),
           "referencia_invalida")
    exigir(isinstance(snapshot, SnapshotRemoto) and _inteiro(snapshot.revisao, 1, _MAX_NUMERO)
           and _inteiro(snapshot.observado_em, 1, _MAX_TEMPO)
           and isinstance(snapshot.registros, tuple) and type(snapshot.autenticado_na_simulacao) is bool,
           "snapshot_invalido")
    exigir(len(ativos) + len(excluidos) + len(snapshot.registros) <= _MAX_ITENS,
           "limite_laboratorio")
    locais, remotos = defaultdict(list), defaultdict(list)
    for grupo, linhas in (("ativos", ativos), ("excluidos", excluidos)):
        for item in linhas:
            _validar_local(item)
            locais[item["id"]].append((grupo, dict(item)))
    for item in snapshot.registros:
        exigir(isinstance(item, RegistroRemoto) and _sintetico(item.id) and
               _sintetico(item.cliente, vazio=True) and _sintetico(item.instalacao, vazio=True)
               and item.plano in (*_PLANOS, "") and (item.expira == "" or _data(item.expira))
               and item.estado in ("ativa", "revogada", "excluida"), "registro_remoto_invalido")
        remotos[item.id].append(item)
    # A confirmação diz respeito também às ausências, duplicatas, revisão, confiança e relógio.
    hash_remoto = digest((snapshot.revisao, snapshot.observado_em,
                          sorted(digest(asdict(r)) for r in snapshot.registros)))
    hash_lote = digest(("SEG-01B.1", revisao_lote, agora, _hashes_locais(locais),
                        hash_remoto, snapshot.autenticado_na_simulacao))
    casos = tuple(Caso(lid, tuple(locais[lid]), tuple(remotos[lid]), digest((hash_lote, lid)))
                  for lid in sorted(locais.keys() | remotos.keys()))
    return Evidencia(revisao_lote, agora, snapshot, hash_remoto, hash_lote, casos)


def _hashes_locais(locais):
    return sorted(digest(item) for grupo in locais.values() for item in grupo)


def agrupar_confirmacoes(confirmacoes, evidencia):
    exigir(isinstance(confirmacoes, tuple) and len(confirmacoes) <= _MAX_ITENS,
           "confirmacoes_invalidas")
    ids = {caso.id for caso in evidencia.casos}
    grupos = defaultdict(list)
    for item in confirmacoes:
        exigir(isinstance(item, ConfirmacaoSimulada) and _sintetico(item.id) and item.id in ids
               and _inteiro(item.revisao_lote, 1, _MAX_NUMERO)
               and isinstance(item.evidencia_sha256, str)
               and re.fullmatch(r"[a-f0-9]{64}", item.evidencia_sha256)
               and item.decisao in ("aprovar", "reter"), "confirmacao_invalida")
        grupos[item.id].append(item)
    return grupos, digest(sorted(digest(asdict(c)) for c in confirmacoes))


def classificar(caso, evidencia, confirmacoes, bloqueio=None):
    locais, remotos = caso.locais, caso.remotos
    remoto = evidencia.snapshot
    if (bloqueio == "revogado" or any(r.get("status") == "revogada" for _, r in locais)
            or remoto.autenticado_na_simulacao and any(r.estado == "revogada" for r in remotos)):
        return "revogado", "revogacao_conhecida"
    if (bloqueio == "excluido" or any(g == "excluidos" for g, _ in locais)
            or remoto.autenticado_na_simulacao and any(r.estado == "excluida" for r in remotos)):
        return "excluido", "exclusao_conhecida"
    if max(len(locais), len(remotos), len(confirmacoes)) > 1:
        return "duplicado", "multiplicidade"
    if not locais or not remotos:
        return "dados_insuficientes", "origem_ausente"
    if not remoto.autenticado_na_simulacao or not 0 <= evidencia.agora - remoto.observado_em < IDADE_MAXIMA:
        return "dados_insuficientes", "estado_remoto_indisponivel"
    local, atual = locais[0][1], remotos[0]
    if not all(local.get(k) and getattr(atual, k) for k in ("cliente", "plano", "expira")) or (
        not atual.instalacao or not local.get("emissao") or not local.get("chave")
    ):
        return "dados_insuficientes", "fatos_incompletos"
    if any(local[k] != getattr(atual, k) for k in ("cliente", "plano", "expira")):
        return "conflito", "fatos_divergentes"
    hoje = datetime.fromtimestamp(evidencia.agora, UTC).date().isoformat()
    if not local["emissao"] <= hoje < atual.expira:
        return "dados_insuficientes", "prazo_vencido"
    if not confirmacoes:
        return "pendente", "confirmacao_ausente"
    decisao, = confirmacoes
    if (decisao.revisao_lote, decisao.evidencia_sha256) != (evidencia.revisao, caso.evidencia_sha256):
        return "pendente", "confirmacao_desatualizada"
    if decisao.decisao == "reter":
        return "pendente", "retido"
    return "elegivel", "confirmacao_exata"


def relatorio(linhas):
    estados, motivos = Counter(), Counter()
    for estado, motivo in linhas:
        exigir(estado in ESTADOS and motivo in MOTIVOS, "resultado_invalido")
        estados[estado] += 1
        motivos[motivo] += 1
    return {"estados": dict(sorted(estados.items())), "motivos": dict(sorted(motivos.items()))}
