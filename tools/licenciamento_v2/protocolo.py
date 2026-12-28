"""SEG-02B: verificação pura de contratos v2. Sem emissão ou acesso operacional."""
from base64 import b64decode, urlsafe_b64encode
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_TEMPO = 4_102_444_799
MAX_REVISAO = 2**53 - 1
MAX_OFFLINE = 72 * 3600
MAX_GRACA = 24 * 3600
MAX_CONFIANCA = 30 * 86400
MAX_CORPO = 16_384
MAX_WIRE = 22_000
TIPOS = ("confianca", "licenca", "ativacao", "estado", "autorizacao")
_PAPEIS = frozenset(TIPOS[1:])
_PLANOS = frozenset(("mensal", "trimestral", "semestral", "anual", "vitalicio"))
_HEADER = frozenset(("v", "tipo", "autoridade", "kid", "emitida_em"))
_VINCULO = frozenset(("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256"))
_EXTRAS = {
    "confianca": {"revisao", "expira_em", "chaves"},
    "licenca": {"empresa", "licenca", "revisao", "plano", "direitos", "limite", "inicio", "fim"},
    "ativacao": _VINCULO | {"revisao", "licenca_sha256", "inicio", "fim"},
    "estado": _VINCULO | {"revisao", "licenca_sha256", "ativacao_sha256",
                          "situacao", "revogada_em", "regularizar_ate", "expira_em"},
    "autorizacao": _VINCULO | {"estado_sha256", "inicio", "fim"},
}


class Recusa(ValueError):
    """Falha de contrato com código estável, sem conteúdo recebido."""


def _exigir(condicao, codigo):
    if not condicao:
        raise Recusa(codigo)


def _inteiro(x, maximo=MAX_TEMPO):
    return type(x) is int and 1 <= x <= maximo


def _uuid(x):
    if type(x) is not str or len(x) != 36:
        return False
    try:
        u = UUID(x)
        return u.int != 0 and str(u) == x
    except ValueError:
        return False


def _hex(x):
    return type(x) is str and re.fullmatch("[0-9a-f]{64}", x) is not None


def _pares(pares):
    d = dict(pares)
    _exigir(len(d) == len(pares), "json_duplicado")
    return d


def _numero(_):
    raise Recusa("numero_invalido")


def _canonico(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")


def _b64(dados):
    return urlsafe_b64encode(dados).rstrip(b"=")


def _decodificar(texto):
    _exigir(re.fullmatch(rb"[A-Za-z0-9_-]+", texto) is not None, "base64_invalida")
    try:
        bruto = b64decode(texto + b"=" * (-len(texto) % 4), altchars=b"-_", validate=True)
    except ValueError:
        raise Recusa("base64_invalida") from None
    _exigir(_b64(bruto) == texto, "base64_nao_canonica")
    return bruto


def _ler(wire, tipo):
    _exigir(type(wire) is bytes and 0 < len(wire) <= MAX_WIRE, "envelope_invalido")
    partes = wire.split(b".")
    _exigir(len(partes) == 3 and partes[0] == b"EQ2", "envelope_invalido")
    corpo, sig = map(_decodificar, partes[1:])
    _exigir(0 < len(corpo) <= (MAX_CORPO if tipo == "confianca" else 4096)
            and len(sig) == 64, "tamanho_invalido")
    try:
        obj = json.loads(corpo.decode("ascii"), object_pairs_hook=_pares,
                         parse_float=_numero, parse_constant=_numero)
        _exigir(type(obj) is dict and _canonico(obj) == corpo, "json_nao_canonico")
    except Recusa:
        raise
    except (ValueError, RecursionError):
        raise Recusa("json_invalido") from None
    _exigir(obj.keys() == _HEADER | _EXTRAS[tipo] and type(obj["v"]) is int
            and obj["v"] == 2 and obj["tipo"] == tipo, "esquema_invalido")
    _exigir(_uuid(obj["autoridade"]) and _uuid(obj["kid"])
            and _inteiro(obj["emitida_em"]), "cabecalho_invalido")
    return obj, corpo, sig


def _assinatura(publica, tipo, corpo, sig):
    _exigir(type(publica) is bytes and len(publica) == 32, "chave_invalida")
    try:
        Ed25519PublicKey.from_public_bytes(publica).verify(
            sig, b"Equipalvo/v2/" + tipo.encode("ascii") + b"\0" + corpo)
    except (InvalidSignature, ValueError):
        raise Recusa("assinatura_invalida") from None


@dataclass(frozen=True, slots=True)
class Piso:
    """Referência externa previamente aceita; não é construída a partir do pacote recebido."""
    revisao: int
    sha256: str

    def __post_init__(self):
        _exigir(_inteiro(self.revisao, MAX_REVISAO) and _hex(self.sha256), "piso_invalido")


@dataclass(frozen=True, slots=True)
class Contexto:
    """Identidade e tempo fornecidos por integração confiável, não pelo envelope."""
    autoridade: str
    empresa: str
    licenca: str
    ativacao: str
    dispositivo: str
    posse_sha256: str
    agora: int
    confianca: Piso
    estado: Piso
    bloqueio_terminal: bool

    def __post_init__(self):
        _exigir(all(_uuid(x) for x in (self.autoridade, self.empresa, self.licenca,
                                      self.ativacao, self.dispositivo))
                and _hex(self.posse_sha256) and _inteiro(self.agora)
                and type(self.confianca) is Piso and type(self.estado) is Piso
                and type(self.bloqueio_terminal) is bool, "contexto_invalido")


@dataclass(frozen=True, slots=True)
class Raiz:
    autoridade: str
    kid: str
    publica: bytes

    def __post_init__(self):
        _exigir(_uuid(self.autoridade) and _uuid(self.kid) and type(self.publica) is bytes
                and len(self.publica) == 32, "raiz_invalida")


@dataclass(frozen=True, slots=True)
class Evidencia:
    """Coerência verificada no instante do contexto; não é decisão de acesso da UI."""
    empresa: str
    licenca: str
    ativacao: str
    dispositivo: str
    plano: str
    direitos: tuple[str, ...]
    limite_dispositivos: int
    revisao_estado: int
    situacao: str
    valida_ate: int


def _digest(wire):
    return sha256(wire).hexdigest()


def _piso(obj, wire, piso):
    _exigir(_inteiro(obj["revisao"], MAX_REVISAO)
            and obj["revisao"] == piso.revisao and _digest(wire) == piso.sha256,
            "referencia_divergente")


def _confianca(wire, raiz, ctx):
    obj, corpo, sig = _ler(wire, "confianca")
    _exigir(obj["autoridade"] == raiz.autoridade == ctx.autoridade
            and obj["kid"] == raiz.kid, "raiz_divergente")
    _assinatura(raiz.publica, "confianca", corpo, sig)
    _piso(obj, wire, ctx.confianca)
    ini, fim = obj["emitida_em"], obj["expira_em"]
    _exigir(_inteiro(fim) and ini <= ctx.agora < fim
            and fim - ini <= MAX_CONFIANCA, "confianca_expirada")
    chaves = obj["chaves"]
    _exigir(type(chaves) is list and 4 <= len(chaves) <= 32, "chaves_invalidas")
    ids, materiais, saida = {raiz.kid}, {raiz.publica}, {}
    for k in chaves:
        _exigir(type(k) is dict and k.keys() == {
            "kid", "papel", "publica", "inicio", "fim"
        }, "chave_invalida")
        _exigir(_uuid(k["kid"]) and type(k["papel"]) is str and k["papel"] in _PAPEIS
                and _hex(k["publica"]) and _inteiro(k["inicio"])
                and _inteiro(k["fim"]) and k["inicio"] < k["fim"], "chave_invalida")
        material = bytes.fromhex(k["publica"])
        _exigir(k["kid"] not in ids and material not in materiais, "chave_reutilizada")
        ids.add(k["kid"])
        materiais.add(material)
        saida[k["kid"]] = (k["papel"], material, k["inicio"], k["fim"])
    _exigir({k[0] for k in saida.values()} == _PAPEIS, "papel_ausente")
    return saida, fim


def _documento(wire, tipo, chaves, ctx):
    obj, corpo, sig = _ler(wire, tipo)
    _exigir(obj["autoridade"] == ctx.autoridade, "autoridade_divergente")
    k = chaves.get(obj["kid"])
    _exigir(k is not None and k[0] == tipo, "chave_nao_autorizada")
    _exigir(k[2] <= obj["emitida_em"] <= ctx.agora < k[3], "chave_fora_da_validade")
    _assinatura(k[1], tipo, corpo, sig)
    return obj, k[3]


def _vinculo(obj, ctx, completo=True):
    campos = _VINCULO if completo else {"empresa", "licenca"}
    _exigir(all(obj[c] == getattr(ctx, c) for c in campos), "vinculo_divergente")


def _vigencia(obj, agora, *, permanente=False):
    inicio, fim = obj["inicio"], obj["fim"]
    _exigir(_inteiro(inicio) and inicio <= agora, "vigencia_invalida")
    if permanente and fim is None:
        return MAX_TEMPO + 1
    _exigir(_inteiro(fim) and inicio <= agora < fim, "vigencia_invalida")
    return fim


def verificar_conjunto(*, raiz: Raiz, contexto: Contexto, confianca: bytes,
                       licenca: bytes, ativacao: bytes, estado: bytes,
                       autorizacao: bytes) -> Evidencia:
    """Valida pacote completo, contra referências exatas fornecidas pelo chamador.

    Não observa rede, não autentica dispositivo, não persiste pisos ou negativas.
    O chamador deve fornecer snapshot corrente conhecido e impedir rollback.
    """
    _exigir(type(raiz) is Raiz and type(contexto) is Contexto, "contexto_invalido")
    ctx = contexto
    _exigir(not ctx.bloqueio_terminal, "bloqueio_terminal")
    chaves, limite = _confianca(confianca, raiz, ctx)
    # Estado negativo autenticado tem precedência sobre direitos e autorização.
    e, ke = _documento(estado, "estado", chaves, ctx)
    _vinculo(e, ctx)
    _piso(e, estado, ctx.estado)
    _exigir(type(e["situacao"]) is str and e["situacao"] in
            ("ativa", "regularizacao", "revogada", "excluida"), "estado_invalido")
    _exigir(e["situacao"] not in ("revogada", "excluida"), "estado_negativo")
    _exigir(_inteiro(e["expira_em"]) and ctx.agora < e["expira_em"]
            and e["expira_em"] - e["emitida_em"] <= MAX_OFFLINE, "estado_expirado")
    graca = MAX_TEMPO + 1
    if e["situacao"] == "regularizacao":
        r, g = e["revogada_em"], e["regularizar_ate"]
        _exigir(_inteiro(r) and _inteiro(g) and r <= e["emitida_em"] <= ctx.agora < g
                and 0 < g - r <= MAX_GRACA, "regularizacao_expirada")
        graca = g
    else:
        _exigir(e["revogada_em"] is None and e["regularizar_ate"] is None, "estado_invalido")

    l, kl = _documento(licenca, "licenca", chaves, ctx)
    _vinculo(l, ctx, completo=False)
    _exigir(_inteiro(l["revisao"], MAX_REVISAO) and type(l["plano"]) is str
            and l["plano"] in _PLANOS and l["direitos"] == ["equipalvo:uso"]
            and _inteiro(l["limite"], 2**31 - 1)
            and (l["fim"] is None) == (l["plano"] == "vitalicio"), "licenca_invalida")
    fim_l = _vigencia(l, ctx.agora, permanente=True)

    a, ka = _documento(ativacao, "ativacao", chaves, ctx)
    _vinculo(a, ctx)
    _exigir(_inteiro(a["revisao"], MAX_REVISAO)
            and a["licenca_sha256"] == e["licenca_sha256"] == _digest(licenca)
            and e["ativacao_sha256"] == _digest(ativacao), "cadeia_divergente")
    fim_a = _vigencia(a, ctx.agora)
    _exigir(l["inicio"] <= a["inicio"] and fim_a <= fim_l
            and l["emitida_em"] <= a["emitida_em"] <= e["emitida_em"], "cadeia_temporal")

    u, ku = _documento(autorizacao, "autorizacao", chaves, ctx)
    _vinculo(u, ctx)
    _exigir(u["estado_sha256"] == _digest(estado), "cadeia_divergente")
    fim_u = _vigencia(u, ctx.agora)
    _exigir(e["emitida_em"] <= u["emitida_em"] <= u["inicio"]
            and a["inicio"] <= u["inicio"] and 0 < fim_u - u["emitida_em"] <= MAX_OFFLINE
            and fim_u <= min(fim_a, fim_l, e["expira_em"], graca), "cadeia_temporal")
    return Evidencia(ctx.empresa, ctx.licenca, ctx.ativacao, ctx.dispositivo,
                     l["plano"], tuple(l["direitos"]), l["limite"], e["revisao"], e["situacao"],
                     min(limite, ke, kl, ka, ku, fim_l, fim_a, fim_u, e["expira_em"], graca))


@dataclass(frozen=True, slots=True)
class EvidenciaNegativa:
    """Estado autenticado; persistir o bloqueio/prazo independentemente da autorização."""
    situacao: str
    revisao: int
    revogada_em: int
    regularizar_ate: int | None
    valida_ate: int


def verificar_negativa(*, raiz: Raiz, contexto: Contexto, confianca: bytes,
                       estado: bytes) -> EvidenciaNegativa:
    """Verifica negativa/regularização sem licença, ativação ou autorização.

    As referências exatas são obtidas por canal confiável separado. A negativa
    autenticada precisa ser registrada mesmo se nenhum direito puder ser verificado.
    A validade do envelope limita a sua aceitação inicial, não a duração
    do bloqueio terminal já persistido pelo integrador.
    """
    _exigir(type(raiz) is Raiz and type(contexto) is Contexto, "contexto_invalido")
    ctx = contexto
    chaves, fim_conf = _confianca(confianca, raiz, ctx)
    e, ke = _documento(estado, "estado", chaves, ctx)
    _vinculo(e, ctx)
    _piso(e, estado, ctx.estado)
    _exigir(type(e["situacao"]) is str and e["situacao"] in
            ("regularizacao", "revogada", "excluida"), "negativa_ausente")
    _exigir(_hex(e["licenca_sha256"]) and _hex(e["ativacao_sha256"]),
            "cadeia_divergente")
    r, g, fim = e["revogada_em"], e["regularizar_ate"], e["expira_em"]
    _exigir(_inteiro(r) and r <= e["emitida_em"] <= ctx.agora
            and _inteiro(fim) and ctx.agora < fim
            and fim - e["emitida_em"] <= MAX_OFFLINE, "negativa_invalida")
    if e["situacao"] == "regularizacao":
        _exigir(not ctx.bloqueio_terminal and _inteiro(g)
                and r <= e["emitida_em"] <= ctx.agora < g
                and 0 < g-r <= MAX_GRACA and fim <= g, "regularizacao_expirada")
    else:
        _exigir(g is None, "negativa_invalida")
    return EvidenciaNegativa(e["situacao"], e["revisao"], r, g, min(fim_conf, ke, fim))
