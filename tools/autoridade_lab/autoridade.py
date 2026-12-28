"""Autoridade simulada: decisão exclusiva, chaves privadas só em memória."""
from dataclasses import dataclass
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.autorizacao_v2.adaptador import Desafio, _vinculo
from tools.autorizacao_v2.protocolo import (
    DOMINIOS, FINALIDADES, MAX_DESAFIO, MAX_REVISAO, MAX_TEMPO,
    Envelope, Recusa, Verificador, _e_hex, _validar_fatos,
    canonico, exigir, identificador, inteiro,
)
from tools.reconciliacao.modelo import IDADE_MAXIMA

_TIPOS = ("autorizacao", "revogacao")
_LIMITE = 2000


@dataclass(frozen=True)
class Resposta:
    checkpoint: Envelope
    aprovacao: Envelope | None


def _publicas(chaves):
    exigir(type(chaves) is dict and chaves.keys() == set(_TIPOS), "chaves_invalidas")
    resultado = {}
    for tipo, item in chaves.items():
        exigir(type(item) is tuple and len(item) == 2 and identificador(item[0])
               and isinstance(item[1], Ed25519PrivateKey), "chaves_invalidas")
        resultado[tipo] = {"kid": item[0], "publica": item[1].public_key().public_bytes_raw().hex()}
    exigir(len({x["kid"] for x in resultado.values()}) == 2
           and len({x["publica"] for x in resultado.values()}) == 2, "chaves_invalidas")
    return resultado


def _tempo(estado, agora):
    exigir(inteiro(agora, MAX_TEMPO) and agora >= estado["agora"], "relogio_regressivo")
    estado["agora"] = agora


def _limites(estado):
    exigir(all(len(estado[k]) <= _LIMITE for k in
               ("licencas", "decisoes", "nonces", "anteriores")), "limite_autoridade")


class AutoridadeLaboratorio:
    """Chamadas administrativas são confiáveis no laboratório, não API de rede."""

    def __init__(self, registro, chaves):
        self._registro = registro
        self._chaves = dict(chaves)
        self._publicas = _publicas(self._chaves)

    def provisionar(self, *, agora):
        exigir(inteiro(agora, MAX_TEMPO), "contexto_invalido")
        self._registro.provisionar({
            "agora": agora, "chaves": self._publicas,
            "anteriores": {v["kid"]: v["publica"] for v in self._publicas.values()},
            "licencas": {}, "decisoes": {}, "nonces": {},
        })

    def _conferir_chaves(self, estado):
        exigir(self._publicas == estado["chaves"], "chaves_desatualizadas")

    def verificador(self):
        """Canal de confiança simulado: somente o conjunto público vigente."""
        with self._registro.transacao() as estado:
            return Verificador({
                (tipo, self._registro.identidade, item["kid"]): bytes.fromhex(item["publica"])
                for tipo, item in estado["chaves"].items()
            })

    def rotacionar(self, novas, *, agora):
        """Corte simultâneo dos domínios; IDs e materiais não são reutilizados."""
        novas = dict(novas)
        publicas = _publicas(novas)
        with self._registro.transacao(gravar=True) as estado:
            self._conferir_chaves(estado)
            _tempo(estado, agora)
            anteriores = estado["anteriores"]
            exigir(all(v["kid"] not in anteriores and v["publica"] not in anteriores.values()
                       for v in publicas.values()), "chave_reutilizada")
            anteriores.update({v["kid"]: v["publica"] for v in publicas.values()})
            estado["chaves"] = publicas
            _limites(estado)
        self._chaves, self._publicas = novas, publicas

    def aprovar(self, reconciliacao, historico, snapshot, *, lid, decisao, agora):
        """Consulta origens próprias da autoridade, injetadas pelo administrador.

        Nenhum desses objetos é fornecido pelo cliente solicitante.
        """
        exigir(identificador(lid) and identificador(decisao), "contexto_invalido")
        with reconciliacao.candidato_atual(historico, snapshot, lid=lid, agora=agora) as (ev, caso):
            fatos = _vinculo(ev, caso)
            _validar_fatos(fatos)
            with self._registro.transacao(gravar=True) as estado:
                self._conferir_chaves(estado)
                _tempo(estado, agora)
                exigir(fatos["inicio"] <= agora < fatos["fim"], "direito_fora_da_validade")
                licencas, decisoes = estado["licencas"], estado["decisoes"]
                exigir(decisao not in decisoes, "decisao_reutilizada")
                anterior = licencas.get(lid)
                if anterior is not None:
                    exigir(anterior["estado"] == "ativa" and anterior["piso"] == 1,
                           "licenca_bloqueada")
                    velhos = anterior["fatos"]
                    exigir(fatos["instalacao"] == velhos["instalacao"], "troca_de_instalacao_pendente")
                    exigir(fatos["revisao_lote"] > velhos["revisao_lote"] and
                           fatos["revisao_remota"] >= velhos["revisao_remota"],
                           "revisao_regressiva")
                    decisoes[anterior["decisao"]]["estado"] = "cancelada"
                decisoes[decisao] = {"licenca": lid, "estado": "pendente",
                                     "evidencia": fatos["evidencia_sha256"]}
                licencas[lid] = {"fatos": fatos, "decisao": decisao, "estado": "ativa",
                                 "piso": 1, "observado": snapshot.observado_em}
                _limites(estado)

    def revogar(self, lid, *, estado_remoto, revisao_remota, agora):
        exigir(identificador(lid) and estado_remoto in ("revogada", "excluida")
               and inteiro(revisao_remota, MAX_REVISAO), "contexto_invalido")
        with self._registro.transacao(gravar=True) as estado:
            self._conferir_chaves(estado)
            _tempo(estado, agora)
            registro = estado["licencas"].get(lid)
            exigir(registro is not None, "licenca_desconhecida")
            exigir(revisao_remota > registro["fatos"]["revisao_remota"], "revisao_regressiva")
            registro["fatos"]["revisao_remota"] = revisao_remota
            if registro["estado"] == "ativa":
                registro["estado"] = estado_remoto
            decisao = estado["decisoes"][registro["decisao"]]
            if decisao["estado"] == "pendente":
                decisao["estado"] = "cancelada"

    def _assinar(self, tipo, desafio, fatos, agora, **extras):
        kid, chave = self._chaves[tipo]
        corpo = canonico({
            "protocolo": 2, "tipo": tipo, "finalidade": FINALIDADES[tipo],
            "autoridade": self._registro.identidade, "kid": kid, "emitida_em": agora,
            "valida_ate": min(agora+30, MAX_TEMPO,
                              fatos["fim"] if tipo == "autorizacao" else MAX_TEMPO),
            "fatos": fatos, "desafio": desafio.nonce, **extras,
        })
        return Envelope(corpo, chave.sign(DOMINIOS[tipo]+corpo))

    def responder(self, desafio, *, instalacao_autenticada, agora, somente_checkpoint=False):
        """Reserva a decisão irrevogavelmente antes de entregar a resposta."""
        exigir(isinstance(desafio, Desafio) and identificador(desafio.licenca)
               and identificador(instalacao_autenticada)
               and desafio.instalacao == instalacao_autenticada and _e_hex(desafio.nonce)
               and inteiro(desafio.iniciado_em, MAX_TEMPO)
               and inteiro(agora, MAX_TEMPO) and agora < MAX_TEMPO
               and 0 <= agora-desafio.iniciado_em < MAX_DESAFIO
               and type(somente_checkpoint) is bool, "desafio_invalido")
        with self._registro.transacao(gravar=True) as estado:
            self._conferir_chaves(estado)
            _tempo(estado, agora)
            registro = estado["licencas"].get(desafio.licenca)
            exigir(registro is not None, "licenca_desconhecida")
            fatos = registro["fatos"]
            exigir(fatos["instalacao"] == instalacao_autenticada, "instalacao_divergente")
            nonce = sha256(desafio.nonce.encode("ascii")).hexdigest()
            exigir(nonce not in estado["nonces"], "desafio_reutilizado")
            estado["nonces"][nonce] = desafio.licenca
            decisao = estado["decisoes"][registro["decisao"]]
            aprovacao = None
            if (not somente_checkpoint and registro["estado"] == "ativa"
                    and registro["piso"] == 1 and decisao["estado"] == "pendente"
                    and fatos["inicio"] <= agora < fatos["fim"]
                    and 0 <= agora-registro["observado"] < IDADE_MAXIMA):
                aprovacao = self._assinar("autorizacao", desafio, fatos, agora,
                                           decisao=registro["decisao"])
                decisao["estado"] = "consumida"
                registro["piso"] = 2
            checkpoint = self._assinar("revogacao", desafio, fatos, agora,
                                        estado=registro["estado"], piso_protocolo=registro["piso"])
            _limites(estado)
            resposta = Resposta(checkpoint, aprovacao)
        return resposta
