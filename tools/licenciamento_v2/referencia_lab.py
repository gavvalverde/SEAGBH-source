"""SEG-02E.2a: referência autenticada, desafio e intervalo temporal em memória.

Canal de mensagens experimental. Não é TLS, gate de acesso, custódia real
ou fonte de tempo resistente a comprometimento do sistema operacional.
"""
from dataclasses import asdict, dataclass, field
import json
from secrets import token_hex
from threading import Lock
from time import monotonic_ns

from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.autoridade_lab import AutoridadeLicenciamentoLab

_DOM_PEDIDO = b"Equipalvo/lab/v2/pedido-referencia\0"
_DOM_RESPOSTA = b"Equipalvo/lab/v2/referencia-autoritativa\0"
_NS = 1_000_000_000
_MAX_JANELA = 30
_CAMPOS = ("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256")


@dataclass(frozen=True, slots=True)
class ChaveReferencia:
    """Pin externo dedicado, nunca escolhido pelo envelope ou manifesto."""
    autoridade: str
    kid: str
    publica: bytes
    inicio: int
    fim: int

    def __post_init__(self):
        p._exigir(p._uuid(self.autoridade) and p._uuid(self.kid)
                  and type(self.publica) is bytes and len(self.publica) == 32
                  and p._inteiro(self.inicio) and p._inteiro(self.fim)
                  and self.inicio < self.fim, "pin_invalido")


@dataclass(frozen=True, slots=True)
class PedidoReferencia:
    autoridade: str
    empresa: str
    licenca: str
    ativacao: str
    dispositivo: str
    posse_sha256: str
    nonce: str = field(repr=False)

    def __post_init__(self):
        p._exigir(all(p._uuid(x) for x in (self.autoridade, self.empresa, self.licenca,
                                          self.ativacao, self.dispositivo))
                  and p._hex(self.posse_sha256) and p._hex(self.nonce), "pedido_invalido")

    def mensagem(self):
        return _DOM_PEDIDO + p._canonico(asdict(self))


@dataclass(frozen=True, slots=True)
class ReferenciaAutenticada:
    contexto: p.Contexto
    regularizar_ate: int | None
    expira_em: int


def _verificar_sig(publica, mensagem, sig):
    p._exigir(type(sig) is bytes and len(sig) == 64, "assinatura_invalida")
    try:
        p.Ed25519PublicKey.from_public_bytes(publica).verify(sig, mensagem)
    except (p.InvalidSignature, ValueError):
        raise p.Recusa("assinatura_invalida") from None


def _ler(wire):
    p._exigir(type(wire) is bytes and 0 < len(wire) <= 6000, "referencia_invalida")
    partes = wire.split(b".")
    p._exigir(len(partes) == 3 and partes[0] == b"EQR2", "referencia_invalida")
    corpo, sig = map(p._decodificar, partes[1:])
    p._exigir(0 < len(corpo) <= 4096 and len(sig) == 64, "referencia_invalida")
    try:
        d = json.loads(corpo.decode("ascii"), object_pairs_hook=p._pares,
                       parse_float=p._numero, parse_constant=p._numero)
        p._exigir(type(d) is dict and p._canonico(d) == corpo
                  and d.keys() == {"v", "tipo", "kid", "autoridade", "nonce", *_CAMPOS,
                                   "agora", "confianca", "estado", "bloqueio_terminal",
                                   "regularizar_ate", "expira_em"}
                  and type(d["v"]) is int and d["v"] == 2 and d["tipo"] == "referencia",
                  "referencia_invalida")
    except p.Recusa:
        raise
    except (ValueError, RecursionError):
        raise p.Recusa("referencia_invalida") from None
    return d, corpo, sig


def _piso(d):
    p._exigir(type(d) is dict and d.keys() == {"revisao", "sha256"}, "piso_invalido")
    return p.Piso(**d)


def _validar_pin(pin, raiz):
    p._exigir(type(pin) is ChaveReferencia and type(raiz) is p.Raiz
              and pin.autoridade == raiz.autoridade and pin.kid != raiz.kid
              and pin.publica != raiz.publica, "pin_incompativel")


class EmissorReferenciaLab:
    """Atesta snapshot da autoridade, sem aceitar piso ou tempo do solicitante.

    O assinador dedicado recebe (kid, mensagem), não é o assinador dos quatro
    papéis. Não armazena chave privada. Nenhuma emissão de licença ou vaga.
    """

    def __init__(self, autoridade, pin, *, assinar):
        p._exigir(type(autoridade) is AutoridadeLicenciamentoLab, "contexto_invalido")
        _validar_pin(pin, autoridade.raiz)
        self.autoridade, self.pin, self.assinar = autoridade, pin, assinar

    def responder(self, pedido, prova):
        p._exigir(type(pedido) is PedidoReferencia
                  and pedido.autoridade == self.pin.autoridade, "pedido_invalido")
        a, pin = self.autoridade, self.pin
        with a.registro.transacao(gravar=True) as d:
            a._raiz_atual(d)
            agora = a._agora(d)
            p._exigir(pin.inicio <= agora < pin.fim, "pin_fora_da_validade")
            p._exigir(pin.kid not in d["anteriores"] and
                      pin.publica.hex() not in d["anteriores"].values(), "chave_reutilizada")
            p._exigir(all(dev["publica"] != pin.publica.hex()
                          for lic in d["licencas"].values()
                          for dev in lic["dispositivos"].values()), "chave_reutilizada")
            l = a._licenca(d, pedido.licenca)
            dispositivo = a._dispositivo(l, pedido.dispositivo)
            publica = bytes.fromhex(dispositivo["publica"])
            p._exigir(l["empresa"] == pedido.empresa
                      and dispositivo["ativacao"] == pedido.ativacao
                      and p._digest(publica) == pedido.posse_sha256, "vinculo_divergente")
            _verificar_sig(publica, pedido.mensagem(), prova)
            # Valida manifesto armazenado na emissão original, inclusive expirado.
            # Uma negativa do registro não depende da vigência do pacote positivo.
            manifesto = d["chaves"]["manifesto"].encode("ascii")
            obj, _, _ = p._ler(manifesto, "confianca")
            piso, papeis, _ = a._manifesto(manifesto, obj["emitida_em"])
            p._exigir(piso.revisao == d["chaves"]["revisao"], "referencia_divergente")
            p._exigir(all(pin.kid != k[0] and pin.publica != k[1]
                          for k in papeis.values()), "chave_reutilizada")
            est = dispositivo["estado"].encode("ascii")
            obj, _, _ = p._ler(est, "estado")
            p._exigir(obj["revisao"] == dispositivo["revisao"]
                      and p._digest(est) == dispositivo["digest"]
                      and all(obj[k] == getattr(pedido, k) for k in _CAMPOS)
                      and obj["autoridade"] == pedido.autoridade, "referencia_divergente")
            terminal = a._terminal(l, agora)
            prazo = None if terminal else l.get("regularizar_ate")
            expira = min(agora+_MAX_JANELA, pin.fim, p.MAX_TEMPO)
            p._exigir(agora < expira, "referencia_expirada")
            corpo = p._canonico(dict(v=2, tipo="referencia", kid=pin.kid,
                **asdict(pedido), agora=agora, confianca=asdict(piso),
                estado=asdict(p.Piso(dispositivo["revisao"], dispositivo["digest"])),
                bloqueio_terminal=terminal, regularizar_ate=prazo, expira_em=expira))
            sig = self.assinar(pin.kid, _DOM_RESPOSTA+corpo)
            _verificar_sig(pin.publica, _DOM_RESPOSTA+corpo, sig)
            wire = b"EQR2."+p._b64(corpo)+b"."+p._b64(sig)
        return wire


class SessaoReferenciaLab:
    """Uma tentativa pendente, uso único, com relógio monotônico local injetado.

    O intervalo de tempo conservador só vive neste processo. A persistência
    do piso e a integração com o gate de acesso são responsabilidade de E.2b.
    """

    def __init__(self, raiz, pin, *, empresa, licenca, ativacao, dispositivo,
                 posse_sha256, monotono=monotonic_ns):
        _validar_pin(pin, raiz)
        self.pin, self._monotono = pin, monotono
        self._vinculo = dict(autoridade=raiz.autoridade, empresa=empresa, licenca=licenca,
                            ativacao=ativacao, dispositivo=dispositivo, posse_sha256=posse_sha256)
        PedidoReferencia(**self._vinculo, nonce="0"*64)
        p._exigir(p._digest(pin.publica) != posse_sha256, "chave_reutilizada")
        self._lock = Lock()
        self._pendente = self._ancora = self._ultimo = self._tick = None
        self._terminal = False
        self._prazo = None

    def _ler_tick(self):
        t = self._monotono()
        if type(t) is not int or t < 0 or (self._tick is not None and t < self._tick):
            self._pendente = self._ancora = None
            raise p.Recusa("monotono_regressivo")
        self._tick = t
        return t

    def iniciar(self):
        with self._lock:
            self._pendente = self._ancora = None
            t = self._ler_tick()
            pedido = PedidoReferencia(**self._vinculo, nonce=token_hex(32))
            self._pendente = (pedido, t)
            return pedido

    def receber(self, wire):
        with self._lock:
            pendente, self._pendente = self._pendente, None
            self._ancora = None
            p._exigir(pendente is not None, "tentativa_ausente")
            pedido, inicio = pendente
            t = self._ler_tick()
            p._exigir(t-inicio < _MAX_JANELA*_NS, "tentativa_expirada")
            d, corpo, sig = _ler(wire)
            pin = self.pin
            _verificar_sig(pin.publica, _DOM_RESPOSTA+corpo, sig)
            p._exigir(d["kid"] == pin.kid and
                      all(d[k] == v for k, v in asdict(pedido).items()), "pedido_divergente")
            agora, expira = d["agora"], d["expira_em"]
            p._exigir(p._inteiro(agora) and p._inteiro(expira)
                      and pin.inicio <= agora < expira <= pin.fim
                      and expira-agora <= _MAX_JANELA, "referencia_expirada")
            superior = agora+1+(t-inicio+_NS-1)//_NS
            p._exigir(superior < expira, "referencia_expirada")
            ctx = p.Contexto(**self._vinculo, agora=agora,
                             confianca=_piso(d["confianca"]), estado=_piso(d["estado"]),
                             bloqueio_terminal=d["bloqueio_terminal"])
            prazo = d["regularizar_ate"]
            p._exigir(prazo is None or (p._inteiro(prazo) and agora < prazo
                      and prazo-agora <= p.MAX_GRACA and not ctx.bloqueio_terminal),
                      "regularizacao_invalida")
            if self._ultimo is not None:
                anterior = self._ultimo.contexto
                p._exigir(agora >= anterior.agora, "tempo_autoritativo_regressivo")
                for campo in ("confianca", "estado"):
                    velho, novo = getattr(anterior, campo), getattr(ctx, campo)
                    p._exigir(novo.revisao > velho.revisao or novo == velho,
                              "referencia_regressiva_ou_divergente")
            # Negativas e prazos não se desfazem durante a sessão.
            p._exigir(not self._terminal or ctx.bloqueio_terminal, "terminal_regressivo")
            if self._prazo is not None and not ctx.bloqueio_terminal:
                p._exigir(prazo is not None and prazo <= self._prazo, "regularizacao_regressiva")
            if prazo is not None:
                self._prazo = prazo
            self._terminal = ctx.bloqueio_terminal or (
                self._prazo is not None and superior >= self._prazo)
            ref = ReferenciaAutenticada(ctx, prazo, expira)
            self._ultimo = ref
            self._ancora = (agora, inicio)
            return ref

    def _limites_brutos(self):
        """Chamador mantém lock; limites não implicam autorização."""
        p._exigir(self._ancora is not None, "ancora_ausente")
        t = self._ler_tick()
        agora, inicio = self._ancora
        return agora, agora+1+(t-inicio+_NS-1)//_NS

    def limites(self):
        """Limites para persistir negativas mesmo no vencimento. Não autoriza."""
        with self._lock:
            return self._limites_brutos()

    def intervalo(self):
        """Limites UTC inclusivos conservadores; NÃO autorizam offline sozinhos.

        Inferior é o segundo assinado (não extrapolado); superior incorpora
        resolução de um segundo e toda a latência desde início da tentativa.
        Exige fonte monotônica confiável que conte suspensão. Sem persistência.
        """
        with self._lock:
            agora, superior = self._limites_brutos()
            if superior >= min(self.pin.fim, agora+p.MAX_OFFLINE, p.MAX_TEMPO):
                self._ancora = None
                raise p.Recusa("ancora_expirada")
            if self._prazo is not None and superior >= self._prazo:
                self._terminal = True
            p._exigir(not self._terminal, "bloqueio_terminal")
            return agora, superior
