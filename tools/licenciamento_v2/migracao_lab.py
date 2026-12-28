"""SEG-02E.1: ponte administrativa sintética entre SEG-01B.3 e SEG-02C.

O registro de origem é a fonte de piso. O destino conserva o vínculo imutável
em sua própria transação. Nenhum candidato, cache ou recibo local escolhe piso.
"""
from dataclasses import dataclass

from tools.autorizacao_v2 import protocolo as legado
from tools.autoridade_lab.autoridade import AutoridadeLaboratorio
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.autoridade_lab import AutoridadeLicenciamentoLab

_LIMITE = 2000


@dataclass(frozen=True, slots=True)
class VinculoMigrado:
    empresa: str
    licenca: str
    dispositivo: str
    posse_sha256: str


class MigracaoLicenciamentoLab:
    """Chamadas internas administrativas confiáveis, sem rede nem dados reais."""

    def __init__(self, origem, destino):
        p._exigir(type(origem) is AutoridadeLaboratorio
                  and type(destino) is AutoridadeLicenciamentoLab,
                  "contexto_invalido")
        self.origem, self.destino = origem, destino
        # Ordem fixa de locks: origem B.3, destino C.2. Áreas sem sobreposição.
        areas = [origem._registro.pasta, origem._registro.referencia,
                 destino.registro.pasta, destino.registro.referencia]
        p._exigir(all(a != b and not a.is_relative_to(b)
                      and not b.is_relative_to(a)
                      for i, a in enumerate(areas) for b in areas[i+1:]),
                  "registros_sobrepostos")

    def _chave(self, lid, instalacao):
        p._exigir(legado.identificador(lid) and legado.identificador(instalacao),
                  "contexto_invalido")
        # Um único destino por licença de origem, não por tentativa/instalação.
        return "mig-" + p._digest(p._canonico([self.origem._registro.identidade, lid]))

    def _origem(self, dados, lid, instalacao, agora):
        r = dados["licencas"].get(lid)
        p._exigir(type(r) is dict and p._inteiro(dados["agora"])
                  and agora >= dados["agora"], "origem_indisponivel")
        f = r["fatos"]
        legado._validar_fatos(f)
        p._exigir(f["licenca"] == lid and f["instalacao"] == instalacao,
                  "instalacao_divergente")
        p._exigir(r["estado"] == "ativa", "origem_bloqueada")
        p._exigir(f["inicio"] <= agora < f["fim"], "vigencia_invalida")
        p._exigir(type(r["piso"]) is int and r["piso"] in (1, 2),
                  "piso_indisponivel")
        decisao = dados["decisoes"].get(r["decisao"])
        p._exigir(legado.identificador(r["decisao"]) and type(decisao) is dict
                  and decisao["licenca"] == lid
                  and decisao["evidencia"] == f["evidencia_sha256"]
                  and decisao["estado"] == ("consumida" if r["piso"] == 2 else "pendente"),
                  "decisao_incompativel")
        return r, f

    def _mapa(self, lid, instalacao, r, f, empresa, licenca, dispositivo, publica):
        return {
            "origem": self.origem._registro.identidade, "lid": lid,
            "instalacao": instalacao, "decisao": r["decisao"],
            "fatos_sha256": p._digest(p._canonico(f)),
            "empresa": empresa, "licenca": licenca, "dispositivo": dispositivo,
            "publica": publica.hex(), "piso": 2,
        }

    def _vinculo(self, mapa, d, f):
        l = self.destino._licenca(d, mapa["licenca"])
        ds = self.destino._dispositivo(l, mapa["dispositivo"])
        p._exigir(l["empresa"] == mapa["empresa"] and l["plano"] == f["plano"]
                  and l["inicio"] == f["inicio"] and l["fim"] == f["fim"]
                  and l["direitos"] == f["direitos"] and l["limite"] == 1
                  and ds["publica"] == mapa["publica"], "destino_divergente")
        return VinculoMigrado(mapa["empresa"], mapa["licenca"], mapa["dispositivo"],
                              p._digest(bytes.fromhex(mapa["publica"])))

    def migrar(self, *, lid, instalacao, empresa, licenca, dispositivo, publica):
        """Recupera decisão já consumida ou cadastra destino uma única vez.

        UUIDs e chave pública são uma vinculação administrativa explícita, não
        derivada do candidato. Não emite pacote nem reserva ativação.
        """
        chave = self._chave(lid, instalacao)
        p._exigir(all(p._uuid(x) for x in (empresa, licenca, dispositivo))
                  and type(publica) is bytes and len(publica) == 32,
                  "destino_invalido")
        a = self.destino
        # Fase 1: fixa o destino na decisão consumida ANTES de materializá-lo.
        # Se o destino for restaurado integralmente, a origem preserva a escolha.
        with self.origem._registro.transacao(gravar=True) as o, a.registro.transacao() as d:
            a._raiz_atual(d)
            agora = a._agora(d)
            r, f = self._origem(o, lid, instalacao, agora)
            p._exigir(r["piso"] == 2, "migracao_nao_autorizada")
            # B.3 usa fim finito inclusive para vitalício; C.2 exige fim nulo.
            p._exigir(f["plano"] != "vitalicio", "vitalicio_requer_reconciliacao")
            mapa = self._mapa(lid, instalacao, r, f, empresa, licenca, dispositivo, publica)
            decisao = o["decisoes"][r["decisao"]]
            fixado = decisao.get("destino_v2")
            anterior = d["decisoes"].get(chave)
            p._exigir((fixado is None or fixado == mapa) and
                      (anterior is None or anterior == mapa), "migracao_conflitante")
            if anterior is None:
                p._exigir(not decisao.get("destino_confirmado", False), "destino_perdido")
                # Primeira materialização ou recuperação de destino perdido:
                # não restaurar direitos com observação administrativa antiga.
                p._exigir(p._inteiro(r["observado"]) and
                          0 <= agora-r["observado"] < 86400, "origem_desatualizada")
                p._exigir(licenca not in d["licencas"], "destino_ja_existente")
            else:
                self._vinculo(anterior, d, f)
            decisao["destino_v2"] = mapa
            o["agora"] = agora
        # Fase 2: reabre origem e confere a decisão ainda vigente.
        # O cadastro e mapa no destino são atômicos; nenhuma emissão aqui.
        with self.origem._registro.transacao() as o, a.registro.transacao(gravar=True) as d:
            a._raiz_atual(d)
            agora = a._agora(d)
            r, f = self._origem(o, lid, instalacao, agora)
            p._exigir(r["piso"] == 2 and o["decisoes"][r["decisao"]].get("destino_v2") == mapa
                      and mapa == self._mapa(lid, instalacao, r, f, empresa, licenca, dispositivo, publica),
                      "migracao_conflitante")
            anterior = d["decisoes"].get(chave)
            if anterior is not None:
                p._exigir(anterior == mapa, "migracao_conflitante")
                vinculo = self._vinculo(anterior, d, f)
            else:
                p._exigir(not o["decisoes"][r["decisao"]].get("destino_confirmado", False),
                          "destino_perdido")
                p._exigir(0 <= agora-r["observado"] < 86400, "origem_desatualizada")
                p._exigir(len(d["decisoes"]) < _LIMITE, "limite_migracoes")
                a._cadastrar_licenca(d, empresa=empresa, licenca=licenca, plano=f["plano"],
                                     limite=1, inicio=f["inicio"], fim=f["fim"])
                a._cadastrar_dispositivo(d, agora, licenca, dispositivo, publica)
                d["decisoes"][chave] = mapa
                vinculo = self._vinculo(mapa, d, f)
        # Fase 3: confirma que destino existe antes de liberar gate v2.
        # Se resposta se perder, repetir com mapa intacto é seguro.
        with self.origem._registro.transacao(gravar=True) as o, a.registro.transacao() as d:
            a._raiz_atual(d)
            agora = a._agora(d)
            r, f = self._origem(o, lid, instalacao, agora)
            decisao = o["decisoes"][r["decisao"]]
            p._exigir(r["piso"] == 2 and decisao.get("destino_v2") == mapa
                      and d["decisoes"].get(chave) == mapa, "migracao_conflitante")
            self._vinculo(mapa, d, f)
            decisao["destino_confirmado"] = True
            o["agora"] = agora
        return vinculo

    def verificar(self, *, lid, instalacao, legado_verificar, v2_verificar):
        """Gate online de laboratório, lê o piso independente a cada chamada.

        O callback v2 recebe o vínculo autoritativo. Ambos os callbacks são
        internos, confiáveis, não reentrantes na origem; não devem retornar
        autorização de sessão permanente. Não é uma API offline.
        """
        chave = self._chave(lid, instalacao)
        a = self.destino
        with self.origem._registro.transacao() as o:
            with a.registro.transacao() as d:
                a._raiz_atual(d)
                agora = a._agora(d)
                r, f = self._origem(o, lid, instalacao, agora)
                mapa = d["decisoes"].get(chave)
                if r["piso"] == 1:
                    p._exigir(mapa is None and not o["decisoes"][r["decisao"]].get("destino_v2"),
                              "piso_regressivo")
                    vinculo = None
                else:
                    decisao = o["decisoes"][r["decisao"]]
                    p._exigir(type(mapa) is dict and decisao.get("destino_confirmado") is True,
                              "migracao_pendente")
                    p._exigir(decisao.get("destino_v2") == mapa, "migracao_conflitante")
                    esperado = self._mapa(lid, instalacao, r, f, mapa["empresa"],
                                          mapa["licenca"], mapa["dispositivo"],
                                          bytes.fromhex(mapa["publica"]))
                    p._exigir(mapa == esperado, "migracao_conflitante")
                    vinculo = self._vinculo(mapa, d, f)
                    a._ativa(a._licenca(d, mapa["licenca"]), agora)
            # Solta destino antes de chamar renovação C.2; mantém origem
            # bloqueada até a decisão pontual. O callback deve revalidar C.2.
            if vinculo is None:
                return legado_verificar()
            return v2_verificar(vinculo)
