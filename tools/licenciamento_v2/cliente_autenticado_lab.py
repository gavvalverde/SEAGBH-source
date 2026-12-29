"""SEG-02E.2b: consumidor de referência autenticada e autorização pontual.

Registro distinto de D.1, sem upgrade automático. Positivas e âncora são
voláteis. Pisos, negativas e geração de sessão ficam no registro duplo.
"""
from dataclasses import asdict, replace
from threading import Lock
from time import monotonic_ns

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.identidade_lab import IdentidadeInstalacaoLab
from tools.licenciamento_v2.referencia_lab import SessaoReferenciaLab, _validar_pin

_CAMPOS = ("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256")
_PACOTE = ("confianca", "licenca", "ativacao", "estado", "autorizacao")


class ClienteAutenticadoLab:
    """Fronteira de laboratório para uma ativação já provisionada.

    consultar(pedido, prova) -> bytes EQR2; obter_pacote(ref) -> dict EQ2.
    O segundo callback apenas entrega pacote existente, não renova depois
    da referência. Nenhuma rede, classificação de falha ou fallback implícito.
    """

    def __init__(self, registro, raiz, pin, identidade, *, empresa, licenca,
                 ativacao, dispositivo, posse_sha256, monotono=monotonic_ns):
        _validar_pin(pin, raiz)
        p._exigir(type(registro) is RegistroAutoridade
                  and all(p._uuid(x) for x in (empresa, licenca, ativacao, dispositivo))
                  and registro.identidade == "lab-seg02e2b-"+ativacao
                  and type(identidade) is IdentidadeInstalacaoLab
                  and identidade.autoridade == raiz.autoridade
                  and identidade.dispositivo == dispositivo
                  and p._hex(posse_sha256) and p._digest(pin.publica) != posse_sha256,
                  "contexto_invalido")
        self.registro, self.raiz, self.pin = registro, raiz, pin
        self.identidade, self._monotono = identidade, monotono
        self._vinculo = dict(empresa=empresa, licenca=licenca, ativacao=ativacao,
                             dispositivo=dispositivo, posse_sha256=posse_sha256)
        self._config = dict(autoridade=raiz.autoridade, kid=raiz.kid,
                            publica=raiz.publica.hex(), **self._vinculo,
                            pin=dict(kid=pin.kid, publica=pin.publica.hex(),
                                     inicio=pin.inicio, fim=pin.fim))
        self._lock = Lock()
        self._ativo = None

    def provisionar(self):
        """Somente ação explícita inicial; nenhuma concessão ou leitura de legado."""
        self.identidade.publica(self._vinculo["posse_sha256"])
        self.registro.provisionar(dict(agora=1, chaves=self._config, anteriores={},
            licencas={"cliente": dict(protocolo=2, confianca=None, estado=None,
                       terminal=False, regularizar_ate=None, geracao=None)},
            decisoes={}, nonces={}))

    def _estado(self, d):
        p._exigir(d["chaves"] == self._config and p._inteiro(d["agora"])
                  and not any(d[k] for k in ("anteriores", "decisoes", "nonces"))
                  and d["licencas"].keys() == {"cliente"}, "registro_incompativel")
        s = d["licencas"]["cliente"]
        p._exigir(type(s) is dict and s.keys() == {
            "protocolo", "confianca", "estado", "terminal", "regularizar_ate", "geracao"
        } and type(s["protocolo"]) is int and s["protocolo"] == 2
            and type(s["terminal"]) is bool
            and (s["regularizar_ate"] is None or p._inteiro(s["regularizar_ate"]))
            and (s["geracao"] is None or p._hex(s["geracao"])),
            "registro_cliente_invalido")
        for k in ("confianca", "estado"):
            v = s[k]
            if v is not None:
                p._exigir(type(v) is dict and v.keys() == {"revisao", "sha256"},
                          "registro_cliente_invalido")
                p.Piso(**v)
        p._exigir((s["confianca"] is None) == (s["estado"] is None),
                  "registro_cliente_invalido")
        return s

    def _prazo(self, s, prazo):
        if prazo is not None:
            anterior = s["regularizar_ate"]
            s["regularizar_ate"] = prazo if anterior is None else min(anterior, prazo)

    def _persistir_referencia(self, geracao, ref):
        """Negativa autenticada sobrevive a conflito de pisos e de concorrência."""
        ctx = ref.contexto
        erro = None
        with self.registro.transacao(gravar=True) as d:
            s = self._estado(d)
            propria = s["geracao"] == geracao
            anterior = s["regularizar_ate"], s["terminal"]
            self._prazo(s, ref.regularizar_ate)
            s["terminal"] = s["terminal"] or ctx.bloqueio_terminal
            if s["regularizar_ate"] is not None and ctx.agora >= s["regularizar_ate"]:
                s["terminal"] = True
            try:
                p._exigir(ctx.agora >= d["agora"], "tempo_autoritativo_regressivo")
                for k in ("confianca", "estado"):
                    velho, novo = s[k], getattr(ctx, k)
                    p._exigir(velho is None or novo.revisao > velho["revisao"]
                              or asdict(novo) == velho, "referencia_regressiva_ou_divergente")
                mudou = ctx.agora != d["agora"] or any(
                    asdict(getattr(ctx, k)) != s[k] for k in ("confianca", "estado"))
                d["agora"] = ctx.agora
                for k in ("confianca", "estado"):
                    s[k] = asdict(getattr(ctx, k))
                if not propria and mudou:
                    s["geracao"] = None
                p._exigir(propria, "tentativa_substituida")
                p._exigir(not s["terminal"], "bloqueio_terminal")
                p._exigir(s["regularizar_ate"] is None or
                          ref.regularizar_ate == s["regularizar_ate"],
                          "regularizacao_regressiva")
            except p.Recusa as exc:
                erro = exc
                if propria or anterior != (s["regularizar_ate"], s["terminal"]):
                    s["geracao"] = None
        if erro is not None:
            raise erro

    def _limites(self, sessao, ref, s, *, online):
        inferior, superior = sessao.limites()
        p._exigir(inferior == ref.contexto.agora, "ancora_divergente")
        prazo = s["regularizar_ate"]
        if prazo is not None and superior >= prazo:
            s["terminal"] = True
        p._exigir(not s["terminal"], "bloqueio_terminal")
        p._exigir(superior < min(self.pin.fim, inferior+p.MAX_OFFLINE, p.MAX_TEMPO),
                  "ancora_expirada")
        if online:
            p._exigir(superior < ref.expira_em, "referencia_expirada")
        return inferior, superior

    def _conferir_geracao(self, d, s, geracao, ref):
        p._exigir(not s["terminal"], "bloqueio_terminal")
        p._exigir(s["geracao"] == geracao and d["agora"] == ref.contexto.agora
                  and all(s[k] == asdict(getattr(ref.contexto, k))
                          for k in ("confianca", "estado")), "tentativa_substituida")

    def _verificar(self, geracao, sessao, ref, pacote, *, online):
        """Persiste negativa antes de devolver recusa. Revalida os dois extremos."""
        erro, ev, prazo_final = None, None, None
        with self.registro.transacao(gravar=True) as d:
            s = self._estado(d)
            try:
                self._conferir_geracao(d, s, geracao, ref)
                inferior, superior = self._limites(sessao, ref, s, online=online)
                ctx = ref.contexto
                p._exigir(type(pacote) is dict and pacote.keys() <= set(_PACOTE),
                          "pacote_invalido")
                estado = pacote.get("estado")
                if estado is not None:
                    obj, _, _ = p._ler(estado, "estado")
                    if obj["situacao"] in ("regularizacao", "revogada", "excluida"):
                        neg = p.verificar_negativa(raiz=self.raiz, contexto=ctx,
                                    confianca=pacote.get("confianca"), estado=estado)
                        if neg.situacao == "regularizacao":
                            self._prazo(s, neg.regularizar_ate)
                            if superior >= s["regularizar_ate"]:
                                s["terminal"] = True
                        else:
                            s["terminal"] = True
                p._exigir(not s["terminal"], "bloqueio_terminal")
                p._exigir(pacote.keys() == set(_PACOTE) and all(
                    type(v) is bytes and 0 < len(v) <= p.MAX_WIRE for v in pacote.values()),
                    "pacote_incompleto")
                ev = p.verificar_conjunto(raiz=self.raiz, contexto=ctx, **pacote)
                chaves, _ = p._confianca(pacote["confianca"], self.raiz, ctx)
                p._exigir(all(k != self.pin.kid and v[1] != self.pin.publica
                              for k, v in chaves.items()), "chave_reutilizada")
                p._exigir(p.verificar_conjunto(raiz=self.raiz,
                            contexto=replace(ctx, agora=superior), **pacote) == ev,
                          "intervalo_divergente")
                prazo = s["regularizar_ate"]
                if prazo is not None:
                    p._exigir(ev.situacao == "regularizacao" and ev.valida_ate <= prazo,
                              "regularizacao_incompativel")
                else:
                    p._exigir(ev.situacao == "ativa", "regularizacao_incompativel")
                p._exigir(ev.valida_ate > superior, "vigencia_invalida")
                prazo_final = prazo
            except p.Recusa as exc:
                erro = exc
                if s["geracao"] == geracao or s["terminal"]:
                    s["geracao"] = None
        if erro is not None:
            raise erro
        # A escrita pode consumir tempo. Reamostra após commit antes de liberar.
        # Se cruzar prazo de regularização, registra terminal em outra transação.
        inferior, superior = sessao.limites()
        if prazo_final is not None and superior >= prazo_final:
            with self.registro.transacao(gravar=True) as d:
                s = self._estado(d)
                self._prazo(s, prazo_final)
                s["terminal"], s["geracao"] = True, None
            raise p.Recusa("bloqueio_terminal")
        p._exigir(superior < min(self.pin.fim, inferior+p.MAX_OFFLINE,
                                 ev.valida_ate, p.MAX_TEMPO)
                  and (not online or superior < ref.expira_em), "vigencia_invalida")
        return ev

    def sincronizar(self, *, consultar, obter_pacote):
        """Invalida autorização anterior ANTES de chamar transporte ou chave.

        obter_pacote só roda após persistir referência autenticada. Uma
        exceção de callback, validação ou armazenamento nunca vira offline.
        """
        with self._lock:
            self._ativo = None
            sessao = SessaoReferenciaLab(self.raiz, self.pin, **self._vinculo,
                                         monotono=self._monotono)
            pedido = sessao.iniciar()
            geracao = pedido.nonce
            with self.registro.transacao(gravar=True) as d:
                s = self._estado(d)
                s["geracao"] = geracao
            prova = self.identidade.assinar_pedido_referencia(pedido,
                empresa=pedido.empresa, licenca=pedido.licenca,
                ativacao=pedido.ativacao, esperado=pedido.posse_sha256)
            ref = sessao.receber(consultar(pedido, prova))
            self._persistir_referencia(geracao, ref)
            pacote = obter_pacote(ref)
            p._exigir(type(pacote) is dict, "pacote_invalido")
            pacote = dict(pacote)
            ev = self._verificar(geracao, sessao, ref, pacote, online=True)
            self._ativo = (geracao, sessao, ref, pacote)
            return ev

    def verificar_offline(self):
        """Somente chamada explícita de integrador confiável na mesma sessão."""
        with self._lock:
            ativo, self._ativo = self._ativo, None
            p._exigir(ativo is not None, "ancora_ausente")
            self.identidade.publica(self._vinculo["posse_sha256"])
            ev = self._verificar(*ativo, online=False)
            self._ativo = ativo
            return ev
