"""SEG-02D.1: cliente experimental, sem UI, rede ou fallback legado.

O integrador fornece identidade provisionada, referência autenticada e relógio
confiável. O armazenamento duplo é uma simulação local, não um TPM.
"""
from dataclasses import asdict

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.licenciamento_v2 import protocolo as p

_CAMPOS = ("empresa", "licenca", "ativacao", "dispositivo", "posse_sha256")
_PACOTE = ("confianca", "licenca", "ativacao", "estado", "autorizacao")


class ClienteLicenciamentoLab:
    """Uma instalação/ativação v2 por registro. Provisionamento explícito."""

    def __init__(self, registro, raiz, *, empresa, licenca, ativacao, dispositivo,
                 posse_sha256, relogio):
        p._exigir(type(raiz) is p.Raiz and type(registro) is RegistroAutoridade
                  and all(p._uuid(x) for x in (empresa, licenca, ativacao, dispositivo))
                  and p._hex(posse_sha256)
                  and registro.identidade == "lab-seg02d-" + ativacao,
                  "contexto_invalido")
        self.registro = registro
        self.raiz = raiz
        self.relogio = relogio
        self._identidade = dict(empresa=empresa, licenca=licenca, ativacao=ativacao,
                                dispositivo=dispositivo, posse_sha256=posse_sha256)
        self._config = dict(autoridade=raiz.autoridade, kid=raiz.kid,
                            publica=raiz.publica.hex(), **self._identidade)

    def provisionar(self):
        """Nunca chamado automaticamente após perda/corrupção do registro."""
        agora = self.relogio()
        p._exigir(p._inteiro(agora), "relogio_invalido")
        self.registro.provisionar({
            "agora": agora, "chaves": self._config, "anteriores": {},
            "licencas": {"cliente": {"protocolo": 2, "confianca": None, "estado": None,
                                     "terminal": False, "regularizar_ate": None,
                                     "pacote": None}},
            "decisoes": {}, "nonces": {},
        })

    def _carregar(self, d):
        p._exigir(d["chaves"] == self._config, "identidade_divergente")
        s = d["licencas"].get("cliente")
        p._exigir(type(s) is dict and s.keys() == {
            "protocolo", "confianca", "estado", "terminal", "regularizar_ate", "pacote"
        } and type(s["protocolo"]) is int and s["protocolo"] == 2
            and type(s["terminal"]) is bool and p._inteiro(d["agora"]),
            "registro_cliente_invalido")
        p._exigir(s["regularizar_ate"] is None or p._inteiro(s["regularizar_ate"]),
                  "registro_cliente_invalido")
        for campo in ("confianca", "estado"):
            v = s[campo]
            if v is not None:
                p._exigir(type(v) is dict and v.keys() == {"revisao", "sha256"},
                          "registro_cliente_invalido")
                p.Piso(**v)
        p._exigir((s["confianca"] is None) == (s["estado"] is None),
                  "registro_cliente_invalido")
        return s

    def _tempo(self, d, s):
        agora = self.relogio()
        p._exigir(p._inteiro(agora), "relogio_invalido")
        p._exigir(agora >= d["agora"], "relogio_regressivo")
        # Persistir também quando a verificação posterior recusar acesso.
        d["agora"] = agora
        prazo = s["regularizar_ate"]
        if prazo is not None and agora >= prazo:
            s["terminal"] = True
            s["pacote"] = None
        return agora

    def _validar_referencia(self, ctx, agora, s):
        p._exigir(type(ctx) is p.Contexto and ctx.autoridade == self.raiz.autoridade
                  and all(getattr(ctx, k) == self._identidade[k] for k in _CAMPOS),
                  "identidade_divergente")
        # Perfil de laboratório: mesma amostra de segundo UTC confiável.
        p._exigir(ctx.agora == agora, "referencia_sem_frescor")
        for campo in ("confianca", "estado"):
            anterior = s[campo]
            novo = getattr(ctx, campo)
            if anterior is not None:
                p._exigir(novo.revisao > anterior["revisao"] or
                          (novo.revisao == anterior["revisao"] and novo.sha256 == anterior["sha256"]),
                          "referencia_regressiva_ou_divergente")
        # Só alterar depois de validar ambas, mesmo se o pacote falhar.
        s["confianca"] = asdict(ctx.confianca)
        s["estado"] = asdict(ctx.estado)
        s["terminal"] = s["terminal"] or ctx.bloqueio_terminal

    def _contexto(self, agora, s):
        p._exigir(s["confianca"] is not None and s["estado"] is not None,
                  "referencia_ausente")
        return p.Contexto(self.raiz.autoridade, **self._identidade, agora=agora,
                          confianca=p.Piso(**s["confianca"]), estado=p.Piso(**s["estado"]),
                          bloqueio_terminal=s["terminal"])

    def _positiva(self, ctx, s, pacote):
        p._exigir(not s["terminal"], "bloqueio_terminal")
        ev = p.verificar_conjunto(raiz=self.raiz, contexto=ctx, **pacote)
        prazo = s["regularizar_ate"]
        if prazo is not None:
            p._exigir(ev.situacao == "regularizacao" and ev.valida_ate <= prazo,
                      "regularizacao_incompativel")
        return ev

    def sincronizar(self, *, referencia, confianca=None, estado=None, licenca=None,
                    ativacao=None, autorizacao=None):
        """Recebe referência por canal confiável separado do pacote candidato.

        Não deduz pisos/identidade da mensagem. Negativa e pisos são gravados
        antes de devolver recusa por falta de autorização. Uma sincronização
        recusada invalida cache anterior; não é indisponibilidade de rede.
        """
        erro, resultado = None, None
        with self.registro.transacao(gravar=True) as d:
            s = self._carregar(d)
            agora = self._tempo(d, s)
            s["pacote"] = None
            try:
                self._validar_referencia(referencia, agora, s)
                ctx = self._contexto(agora, s)
                if estado is not None:
                    e, _, _ = p._ler(estado, "estado")
                    if e["situacao"] in ("regularizacao", "revogada", "excluida"):
                        neg = p.verificar_negativa(raiz=self.raiz, contexto=ctx,
                                                  confianca=confianca, estado=estado)
                        if neg.situacao == "regularizacao":
                            antigo = s["regularizar_ate"]
                            s["regularizar_ate"] = min(antigo, neg.regularizar_ate) if antigo is not None else neg.regularizar_ate
                        else:
                            s["terminal"] = True
                p._exigir(not s["terminal"], "bloqueio_terminal")
                pacote = dict(confianca=confianca, estado=estado, licenca=licenca,
                              ativacao=ativacao, autorizacao=autorizacao)
                resultado = self._positiva(self._contexto(agora, s), s, pacote)
                s["pacote"] = {k: pacote[k].decode("ascii") for k in _PACOTE}
            except p.Recusa as exc:
                erro = exc
        # A exceção só sai depois dos dois commits, inclusive negativas.
        if erro is not None:
            raise erro
        return resultado

    def invalidar_cache(self):
        """Bloqueia reutilização offline antes de iniciar tentativa online."""
        with self.registro.transacao(gravar=True) as d:
            s = self._carregar(d)
            self._tempo(d, s)
            s["pacote"] = None

    def verificar_offline(self):
        """Somente quando integração constatar indisponibilidade real.

        Revalida assinaturas e todos os prazos. O piso 2 é obrigatório,
        não existe retorno ou tentativa automática de autorização HMAC.
        """
        erro, resultado = None, None
        with self.registro.transacao(gravar=True) as d:
            s = self._carregar(d)
            agora = self._tempo(d, s)
            try:
                p._exigir(not s["terminal"], "bloqueio_terminal")
                cache = s["pacote"]
                p._exigir(type(cache) is dict and cache.keys() == set(_PACOTE)
                          and all(type(v) is str and 0 < len(v) <= p.MAX_WIRE
                                  and v.isascii() for v in cache.values()),
                          "cache_indisponivel")
                pacote = {k: cache[k].encode("ascii") for k in _PACOTE}
                resultado = self._positiva(self._contexto(agora, s), s, pacote)
            except p.Recusa as exc:
                s["pacote"] = None
                erro = exc
        if erro is not None:
            raise erro
        return resultado
