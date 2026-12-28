"""Perfil Ed25519 de laboratório. Nenhuma chave privada é carregada aqui."""
from dataclasses import dataclass, field
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DOMINIOS = {
    "autorizacao": b"Equipalvo/lab/v2/autorizacao-migracao\0",
    "licenca": b"Equipalvo/lab/v2/licenca\0",
    "revogacao": b"Equipalvo/lab/v2/checkpoint-revogacao\0",
}
FINALIDADES = {
    "autorizacao": "autorizar-migracao",
    "licenca": "verificar-licenca",
    "revogacao": "reconciliar-estado",
}
_HEADER = {"protocolo", "tipo", "finalidade", "autoridade", "kid", "emitida_em", "valida_ate", "fatos"}
_EXTRAS = {
    "autorizacao": {"desafio", "decisao"},
    "licenca": {"decisao"},
    "revogacao": {"desafio", "estado", "piso_protocolo"},
}
_FATOS = {"licenca", "instalacao", "plano", "direitos", "inicio", "fim",
          "revisao_lote", "revisao_remota", "evidencia_sha256"}
_PLANOS = {"mensal", "trimestral", "semestral", "anual", "vitalicio"}
MAX_TEMPO = 4_102_444_799
MAX_REVISAO = 2**53 - 1
MAX_DESAFIO = 60
MAX_AUTORIZACAO = 120
_ID = re.compile(r"lab-[a-z0-9-]{1,64}")
_SHA256 = re.compile(r"[a-f0-9]{64}")


class Recusa(ValueError):
    """Códigos estáveis, sem conteúdo dos envelopes."""


def exigir(condicao, codigo):
    if not condicao:
        raise Recusa(codigo)


def identificador(valor):
    return isinstance(valor, str) and bool(_ID.fullmatch(valor))


def inteiro(valor, maximo):
    return type(valor) is int and 1 <= valor <= maximo


def canonico(valor):
    """Perfil restrito. JSON ASCII ordenado, sem espaços, floats ou extensões no esquema."""
    return json.dumps(valor, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


def _pares(pares):
    obj = dict(pares)
    exigir(len(pares) == len(obj), "chave_json_duplicada")
    return obj


def _recusar_numero(_):
    raise Recusa("numero_invalido")


def _ler_canonico(dados):
    exigir(type(dados) is bytes and 0 < len(dados) <= 4096, "corpo_invalido")
    try:
        doc = json.loads(dados.decode("ascii"), object_pairs_hook=_pares,
                         parse_float=_recusar_numero, parse_constant=_recusar_numero)
        exigir(type(doc) is dict and canonico(doc) == dados, "canonico_divergente")
    except Recusa:
        raise
    except (ValueError, RecursionError):
        raise Recusa("json_invalido") from None
    return doc


def _e_hex(valor):
    return isinstance(valor, str) and bool(_SHA256.fullmatch(valor))


def _validar_fatos(fatos):
    exigir(type(fatos) is dict and fatos.keys() == _FATOS, "fatos_invalidos")
    exigir(all(identificador(fatos[k]) for k in ("licenca", "instalacao")) and
           isinstance(fatos["plano"], str) and fatos["plano"] in _PLANOS and
           fatos["direitos"] == ["equipalvo:uso"] and _e_hex(fatos["evidencia_sha256"]),
           "fatos_invalidos")
    exigir(all(inteiro(fatos[k], MAX_TEMPO) for k in ("inicio", "fim"))
           and fatos["inicio"] < fatos["fim"], "vigencia_invalida")
    exigir(all(inteiro(fatos[k], MAX_REVISAO) for k in ("revisao_lote", "revisao_remota")),
           "revisao_invalida")


@dataclass(frozen=True)
class Envelope:
    corpo: bytes = field(repr=False)
    assinatura: bytes = field(repr=False)


class Verificador:
    """A configuração de confiança pertence ao chamador, fora dos envelopes."""

    def __init__(self, chaves_publicas: dict[tuple[str, str, str], bytes]):
        self._chaves = {}
        material_por_dominio = {}
        for (tipo, autoridade, kid), dados in chaves_publicas.items():
            exigir(isinstance(tipo, str) and tipo in DOMINIOS and identificador(autoridade)
                   and identificador(kid) and type(dados) is bytes and len(dados) == 32,
                   "confianca_invalida")
            anterior = material_por_dominio.setdefault(dados, tipo)
            exigir(anterior == tipo, "chave_compartilhada_entre_dominios")
            self._chaves[tipo, autoridade, kid] = Ed25519PublicKey.from_public_bytes(dados)

    def verificar(self, envelope: Envelope, *, tipo: str, agora: int, instalacao: str):
        exigir(isinstance(tipo, str) and tipo in DOMINIOS and inteiro(agora, MAX_TEMPO)
               and identificador(instalacao), "contexto_invalido")
        exigir(isinstance(envelope, Envelope) and type(envelope.assinatura) is bytes
               and len(envelope.assinatura) == 64, "assinatura_invalida")
        doc = _ler_canonico(envelope.corpo)
        exigir(type(doc.get("protocolo")) is int and doc["protocolo"] == 2, "protocolo_invalido")
        exigir(doc.keys() == _HEADER | _EXTRAS[tipo] and doc["tipo"] == tipo
               and doc["finalidade"] == FINALIDADES[tipo], "dominio_invalido")
        _validar_fatos(doc["fatos"])
        exigir(identificador(doc["autoridade"]) and identificador(doc["kid"]),
               "autoridade_invalida")
        chave = self._chaves.get((tipo, doc["autoridade"], doc["kid"]))
        exigir(chave is not None, "autoridade_indisponivel")
        try:
            chave.verify(envelope.assinatura, DOMINIOS[tipo] + envelope.corpo)
        except InvalidSignature:
            raise Recusa("assinatura_invalida") from None

        exigir(doc["fatos"]["instalacao"] == instalacao, "instalacao_divergente")
        inicio, fim = doc["emitida_em"], doc["valida_ate"]
        exigir(inteiro(inicio, MAX_TEMPO) and inteiro(fim, MAX_TEMPO) and inicio <= agora < fim,
               "envelope_fora_da_validade")
        if tipo != "licenca":
            limite = MAX_AUTORIZACAO if tipo == "autorizacao" else MAX_DESAFIO
            exigir(_e_hex(doc["desafio"]) and fim - inicio <= limite, "janela_invalida")
        if tipo in ("autorizacao", "licenca"):
            exigir(identificador(doc["decisao"]), "decisao_invalida")
            exigir(doc["fatos"]["inicio"] <= agora < doc["fatos"]["fim"]
                   and fim <= doc["fatos"]["fim"], "direito_fora_da_validade")
        else:
            exigir(doc["estado"] in ("ativa", "revogada", "excluida")
                   and type(doc["piso_protocolo"]) is int and doc["piso_protocolo"] in (1, 2),
                   "checkpoint_invalido")
        return doc
