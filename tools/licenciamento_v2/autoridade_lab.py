"""SEG-02C.1/C.2: autoridade exclusivamente de laboratório, sem serviços operacionais.

A fronteira administrativa e o relógio são injetados. O adaptador de assinatura
recebe papel, kid e mensagem; nenhuma chave privada é persistida aqui.
"""
from dataclasses import dataclass
from secrets import token_hex
from types import SimpleNamespace
from uuid import uuid4

from tools.autoridade_lab.armazenamento import RegistroAutoridade
from tools.licenciamento_v2 import protocolo as p

_DOMINIO_POSSE = b"Equipalvo/lab/v2/prova-posse\0"
_MAX_DESAFIO = 60
_MAX_ITENS = 2000


@dataclass(frozen=True, slots=True)
class Emissao:
    confianca: bytes
    licenca: bytes
    ativacao: bytes
    estado: bytes
    autorizacao: bytes


@dataclass(frozen=True, slots=True)
class Desafio:
    nonce: str
    mensagem: bytes


class AutoridadeLicenciamentoLab:
    """API interna de laboratório. Métodos administrativos exigem chamador confiável."""

    def __init__(self, registro, raiz, *, assinar, relogio):
        p._exigir(type(registro) is RegistroAutoridade
                  and registro.identidade == "lab-seg02c-" + raiz.autoridade,
                  "registro_incompativel")
        self.registro = registro
        self.raiz = raiz
        self.assinar = assinar
        self.relogio = relogio

    def _agora(self, dados=None):
        agora = self.relogio()
        p._exigir(p._inteiro(agora) and
                  (dados is None or agora >= dados["agora"]), "relogio_regressivo")
        if dados is not None:
            dados["agora"] = agora
        return agora

    def _manifesto(self, manifesto, agora):
        obj, _, _ = p._ler(manifesto, "confianca")
        piso = p.Piso(obj["revisao"], p._digest(manifesto))
        contexto = SimpleNamespace(autoridade=self.raiz.autoridade, agora=agora,
                                   confianca=piso)
        chaves, fim = p._confianca(manifesto, self.raiz, contexto)
        por_papel = {v[0]: (kid, *v[1:]) for kid, v in chaves.items()}
        p._exigir(len(chaves) == len(por_papel) == 4, "manifesto_lab_invalido")
        return piso, por_papel, fim

    def provisionar(self, manifesto):
        """Ação explícita em dois diretórios novos. A raiz não é escolhida pelo manifesto."""
        agora = self._agora()
        piso, chaves, _ = self._manifesto(manifesto, agora)
        p._exigir(all(k[2] <= agora < k[3] for k in chaves.values()), "chave_fora_da_validade")
        p._exigir(piso.revisao == 1, "revisao_inicial_invalida")
        self.registro.provisionar({
            "agora": agora,
            "chaves": {"raiz": self.raiz.publica.hex(), "kid": self.raiz.kid,
                       "manifesto": manifesto.decode("ascii"), "revisao": piso.revisao},
            "anteriores": {kid: publica.hex() for kid, publica, _, _ in chaves.values()},
            "licencas": {}, "decisoes": {}, "nonces": {},
        })

    def _raiz_atual(self, dados):
        p._exigir(dados["chaves"]["raiz"] == self.raiz.publica.hex()
                  and dados["chaves"]["kid"] == self.raiz.kid, "raiz_divergente")

    def _emitir(self, papel, campos, chaves, agora):
        kid, publica, inicio, fim = chaves[papel]
        p._exigir(inicio <= agora < fim, "chave_fora_da_validade")
        obj = {"v": 2, "tipo": papel, "autoridade": self.raiz.autoridade,
               "kid": kid, "emitida_em": agora, **campos}
        corpo = p._canonico(obj)
        mensagem = b"Equipalvo/v2/" + papel.encode("ascii") + b"\0" + corpo
        sig = self.assinar(papel, kid, mensagem)
        p._exigir(type(sig) is bytes and len(sig) == 64, "assinatura_invalida")
        p._assinatura(publica, papel, corpo, sig)
        return b"EQ2." + p._b64(corpo) + b"." + p._b64(sig)

    def cadastrar_licenca(self, *, empresa, licenca, plano, limite, inicio, fim):
        """Decisão administrativa sintética. Não aceita direitos do dispositivo."""
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            self._agora(d)
            self._cadastrar_licenca(d, empresa=empresa, licenca=licenca, plano=plano,
                                   limite=limite, inicio=inicio, fim=fim)

    def _cadastrar_licenca(self, d, *, empresa, licenca, plano, limite, inicio, fim):
        """Operação interna sob a transação da autoridade, compartilhada com E.1."""
        p._exigir(p._uuid(empresa) and p._uuid(licenca) and type(plano) is str
                  and plano in p._PLANOS and p._inteiro(limite, 2000)
                  and p._inteiro(inicio)
                  and ((plano == "vitalicio" and fim is None)
                       or (plano != "vitalicio" and p._inteiro(fim) and inicio < fim)),
                  "licenca_invalida")
        p._exigir(licenca not in d["licencas"] and len(d["licencas"]) < _MAX_ITENS,
                  "licenca_duplicada_ou_limite")
        d["licencas"][licenca] = {
            "empresa": empresa, "licenca": licenca, "plano": plano,
            "limite": limite, "inicio": inicio, "fim": fim, "revisao": 1,
            "direitos": ["equipalvo:uso"], "terminal": False, "dispositivos": {},
            "revogada_em": None, "regularizar_ate": None,
        }

    def _licenca(self, d, licenca):
        p._exigir(p._uuid(licenca) and licenca in d["licencas"], "licenca_desconhecida")
        return d["licencas"][licenca]

    def _terminal(self, l, agora):
        prazo = l.get("regularizar_ate")
        return l["terminal"] or (prazo is not None and agora >= prazo)

    def _ativa(self, l, agora):
        p._exigir(not self._terminal(l, agora), "bloqueio_terminal")
        p._exigir(l["inicio"] <= agora and (l["fim"] is None or agora < l["fim"]),
                  "vigencia_invalida")

    def cadastrar_dispositivo(self, licenca, dispositivo, publica):
        """Pré-vínculo administrativo; conhecer UUID ou gerar chave não cadastra ninguém."""
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            self._cadastrar_dispositivo(d, agora, licenca, dispositivo, publica)

    def _cadastrar_dispositivo(self, d, agora, licenca, dispositivo, publica):
        """Operação interna sob a transação da autoridade."""
        p._exigir(p._uuid(dispositivo) and type(publica) is bytes and len(publica) == 32,
                  "dispositivo_invalido")
        l = self._licenca(d, licenca)
        self._ativa(l, agora)
        p._exigir(l.get("regularizar_ate") is None, "regularizacao_sem_nova_vaga")
        ds = l["dispositivos"]
        p._exigir(dispositivo not in ds and len(ds) < _MAX_ITENS
                  and all(x["publica"] != publica.hex() for x in ds.values()),
                  "dispositivo_duplicado_ou_limite")
        ds[dispositivo] = {"publica": publica.hex(), "ativacao": None, "revisao": 0,
                           "estado": None, "digest": None}

    def _dispositivo(self, l, dispositivo):
        p._exigir(p._uuid(dispositivo) and dispositivo in l["dispositivos"],
                  "dispositivo_desconhecido")
        return l["dispositivos"][dispositivo]

    def _mensagem(self, nonce, n):
        return _DOMINIO_POSSE + p._canonico({"autoridade": self.raiz.autoridade,
                                             "nonce": nonce, **n})

    def iniciar(self, licenca, dispositivo):
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            l = self._licenca(d, licenca)
            self._ativa(l, agora)
            a = self._dispositivo(l, dispositivo)
            prazo = l.get("regularizar_ate")
            p._exigir(prazo is None or a["ativacao"] is not None, "regularizacao_sem_nova_vaga")
            manifesto = d["chaves"]["manifesto"].encode("ascii")
            piso, _, fim = self._manifesto(manifesto, agora)
            # Nonces expirados nunca voltam a valer: clock monotônico persistido.
            d["nonces"] = {k: v for k, v in d["nonces"].items() if agora < v["fim"]}
            p._exigir(len(d["nonces"]) < _MAX_ITENS, "limite_desafios")
            nonce = token_hex(32)
            p._exigir(nonce not in d["nonces"], "nonce_duplicado")
            n = {"empresa": l["empresa"], "licenca": licenca, "dispositivo": dispositivo,
                 "posse_sha256": p._digest(bytes.fromhex(a["publica"])),
                 "confianca": piso.sha256, "inicio": agora,
                 "fim": min(agora + _MAX_DESAFIO, fim, prazo or p.MAX_TEMPO)}
            d["nonces"][nonce] = n
            resultado = Desafio(nonce, self._mensagem(nonce, n))
        return resultado

    def responder(self, nonce, assinatura):
        """Prova de posse + reserva + emissão no mesmo ponto de linearização.

        O resultado não sai antes do commit da referência e do espelho.
        Falha de assinatura/capacidade não confirma a transação.
        """
        p._exigir(p._hex(nonce) and type(assinatura) is bytes and len(assinatura) == 64,
                  "prova_invalida")
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            n = d["nonces"].get(nonce)
            p._exigir(n is not None and n["inicio"] <= agora < n["fim"], "desafio_invalido")
            l = self._licenca(d, n["licenca"])
            self._ativa(l, agora)
            a = self._dispositivo(l, n["dispositivo"])
            publica = bytes.fromhex(a["publica"])
            p._exigir(n["empresa"] == l["empresa"] and n["posse_sha256"] == p._digest(publica),
                      "vinculo_divergente")
            try:
                p.Ed25519PublicKey.from_public_bytes(publica).verify(
                    assinatura, self._mensagem(nonce, n))
            except (p.InvalidSignature, ValueError):
                raise p.Recusa("prova_invalida") from None
            manifesto = d["chaves"]["manifesto"].encode("ascii")
            piso, chaves, fim_conf = self._manifesto(manifesto, agora)
            p._exigir(n["confianca"] == piso.sha256, "desafio_invalido")
            prazo = l.get("regularizar_ate")
            if a["ativacao"] is None:
                p._exigir(prazo is None, "regularizacao_sem_nova_vaga")
                usadas = sum(x["ativacao"] is not None for x in l["dispositivos"].values())
                p._exigir(usadas < l["limite"], "limite_dispositivos")
                a["ativacao"] = str(uuid4())
            p._exigir(a["revisao"] < p.MAX_REVISAO, "limite_revisao")
            a["revisao"] += 1
            v = {"empresa": l["empresa"], "licenca": l["licenca"], "ativacao": a["ativacao"],
                 "dispositivo": n["dispositivo"], "posse_sha256": p._digest(publica)}
            fim = min(agora + p.MAX_OFFLINE, l["fim"] or p.MAX_TEMPO,
                      fim_conf, prazo or p.MAX_TEMPO, *(x[3] for x in chaves.values()))
            p._exigir(agora < fim, "vigencia_invalida")
            lic = self._emitir("licenca", {k: l[k] for k in
                ("empresa", "licenca", "plano", "limite", "inicio", "fim", "revisao", "direitos")},
                chaves, agora)
            ati = self._emitir("ativacao", {**v, "revisao": a["revisao"],
                "licenca_sha256": p._digest(lic), "inicio": agora, "fim": fim}, chaves, agora)
            est = self._emitir("estado", {**v, "revisao": a["revisao"],
                "licenca_sha256": p._digest(lic), "ativacao_sha256": p._digest(ati),
                "situacao": "regularizacao" if prazo is not None else "ativa",
                "revogada_em": l.get("revogada_em") if prazo is not None else None,
                "regularizar_ate": prazo, "expira_em": fim}, chaves, agora)
            aut = self._emitir("autorizacao", {**v, "estado_sha256": p._digest(est),
                "inicio": agora, "fim": fim}, chaves, agora)
            a["estado"], a["digest"] = est.decode("ascii"), p._digest(est)
            del d["nonces"][nonce]
            resultado = Emissao(manifesto, lic, ati, est, aut)
            contexto = p.Contexto(self.raiz.autoridade, **v, agora=agora,
                confianca=piso, estado=p.Piso(a["revisao"], a["digest"]),
                bloqueio_terminal=False)
            p.verificar_conjunto(raiz=self.raiz, contexto=contexto, **{
                k: getattr(resultado, k) for k in Emissao.__dataclass_fields__})
        return resultado

    def referencia(self, licenca, dispositivo):
        """Leitura interna confiável; nunca derive o piso do pacote do dispositivo."""
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            l = self._licenca(d, licenca)
            a = self._dispositivo(l, dispositivo)
            p._exigir(a["ativacao"] is not None, "ativacao_ausente")
            manifesto = d["chaves"]["manifesto"].encode("ascii")
            piso, _, _ = self._manifesto(manifesto, agora)
            terminal = self._terminal(l, agora)
            if not terminal and l.get("regularizar_ate") is not None:
                est, _, _ = p._ler(a["estado"].encode("ascii"), "estado")
                p._exigir(est["situacao"] == "regularizacao"
                          and est["regularizar_ate"] == l["regularizar_ate"], "estado_desatualizado")
            return p.Contexto(self.raiz.autoridade, l["empresa"], licenca, a["ativacao"],
                dispositivo, p._digest(bytes.fromhex(a["publica"])), agora, piso,
                p.Piso(a["revisao"], a["digest"]), terminal)

    def regularizar(self, licenca):
        """Inicia prazo único de 24h, sem novas vagas. Não depende do assinador."""
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            l = self._licenca(d, licenca)
            self._ativa(l, agora)
            if l.get("regularizar_ate") is None:
                l["revogada_em"] = agora
                l["regularizar_ate"] = min(agora + p.MAX_GRACA, p.MAX_TEMPO)
                d["nonces"] = {k: n for k, n in d["nonces"].items() if n["licenca"] != licenca}
            return l["regularizar_ate"]

    def revogar(self, licenca):
        """Negativa autoritativa antes da publicação criptográfica."""
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            self._revogar(d, licenca, agora)

    def _revogar(self, d, licenca, agora):
        """Negativa interna sob transação já aberta; não depende de assinador."""
        l = self._licenca(d, licenca)
        l["terminal"] = True
        if l.get("revogada_em") is None:
            l["revogada_em"] = agora
        d["nonces"] = {k: n for k, n in d["nonces"].items() if n["licenca"] != licenca}

    def publicar_estado(self, licenca, dispositivo):
        """Publica negativa ou regularização, sem emitir autorização ou reservar vaga.

        A decisão administrativa é anterior, persistida independentemente.
        Falha da custódia não reverte essa decisão. A referência é consultada
        separadamente; não se deve deduzir confiança do envelope recebido.
        """
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            l = self._licenca(d, licenca)
            a = self._dispositivo(l, dispositivo)
            p._exigir(a["ativacao"] is not None, "ativacao_ausente")
            terminal = self._terminal(l, agora)
            prazo = l.get("regularizar_ate")
            r = l.get("revogada_em")
            p._exigir((terminal or prazo is not None) and p._inteiro(r)
                      and r <= agora, "negativa_ausente")
            manifesto = d["chaves"]["manifesto"].encode("ascii")
            _, chaves, fim_conf = self._manifesto(manifesto, agora)
            anterior, _, _ = p._ler(a["estado"].encode("ascii"), "estado")
            p._exigir(p._digest(a["estado"].encode("ascii")) == a["digest"]
                      and anterior["revisao"] == a["revisao"], "referencia_divergente")
            fim = min(agora + p.MAX_OFFLINE, fim_conf, chaves["estado"][3],
                      prazo if not terminal else p.MAX_TEMPO)
            p._exigir(agora < fim and a["revisao"] < p.MAX_REVISAO, "vigencia_invalida")
            a["revisao"] += 1
            v = {"empresa": l["empresa"], "licenca": licenca, "ativacao": a["ativacao"],
                 "dispositivo": dispositivo, "posse_sha256": p._digest(bytes.fromhex(a["publica"]))}
            est = self._emitir("estado", {**v, "revisao": a["revisao"],
                "licenca_sha256": anterior["licenca_sha256"],
                "ativacao_sha256": anterior["ativacao_sha256"],
                "situacao": "revogada" if terminal else "regularizacao",
                "revogada_em": r, "regularizar_ate": None if terminal else prazo,
                "expira_em": fim}, chaves, agora)
            a["estado"], a["digest"] = est.decode("ascii"), p._digest(est)
            if terminal:
                l["terminal"] = True
        return est

    def rotacionar(self, manifesto):
        """Corte integral dos quatro papéis, raiz fixa, inclusive após expiração.

        A nova raiz não é escolhida pelo manifesto. Não reabre direitos,
        não reutiliza material/IDs históricos e invalida desafios pendentes.
        """
        with self.registro.transacao(gravar=True) as d:
            self._raiz_atual(d)
            agora = self._agora(d)
            piso, chaves, _ = self._manifesto(manifesto, agora)
            atual = d["chaves"]["manifesto"].encode("ascii")
            obj, _, _ = p._ler(atual, "confianca")
            # Verifica manifesto anterior no seu instante de emissão, mesmo expirado.
            antigo, anteriores, _ = self._manifesto(atual, obj["emitida_em"])
            p._exigir(antigo.revisao == d["chaves"]["revisao"]
                      and piso.revisao == antigo.revisao + 1, "revisao_divergente")
            historico = d["anteriores"]
            for kid, publica, _, _ in anteriores.values():
                p._exigir(historico.get(kid, publica.hex()) == publica.hex(), "historico_divergente")
                historico[kid] = publica.hex()
            p._exigir(len(historico) + 4 <= _MAX_ITENS, "limite_chaves")
            for kid, publica, inicio, fim in chaves.values():
                p._exigir(kid not in historico and publica.hex() not in historico.values(),
                          "chave_reutilizada")
                p._exigir(inicio <= agora < fim, "chave_fora_da_validade")
                historico[kid] = publica.hex()
            d["chaves"]["manifesto"] = manifesto.decode("ascii")
            d["chaves"]["revisao"] = piso.revisao
            d["nonces"] = {}
        return piso
