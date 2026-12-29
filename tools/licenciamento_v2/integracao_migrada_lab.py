"""SEG-02E.3a: composição ponta a ponta do laboratório de migração.

Canal direto e confiável, não API de rede. Ordem de locks: origem, destino,
sem chamar métodos da origem de dentro do destino. Nenhuma rota legada.
"""
from dataclasses import asdict

from tools.autorizacao_v2 import protocolo as legado
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.cliente_autenticado_lab import ClienteAutenticadoLab
from tools.licenciamento_v2.identidade_lab import IdentidadeInstalacaoLab
from tools.licenciamento_v2.migracao_lab import MigracaoLicenciamentoLab, VinculoMigrado
from tools.licenciamento_v2.referencia_lab import (
    EmissorReferenciaLab, PedidoReferencia, _verificar_sig,
)


class IntegracaoMigradaLab:
    """Fronteira integrada de uma licença migrada e confirmada.

    Administrador fornece vínculo a partir de E.1. Revalida ambos os registros
    antes de ativar ou sincronizar, inclusive se esse vínculo vier de backup.
    O relógio do servidor é confiável somente por hipótese de laboratório.
    """

    def __init__(self, migracao, emissor, *, lid, instalacao, vinculo):
        p._exigir(type(migracao) is MigracaoLicenciamentoLab
                  and type(emissor) is EmissorReferenciaLab
                  and emissor.autoridade is migracao.destino
                  and type(vinculo) is VinculoMigrado
                  and all(p._uuid(x) for x in
                          (vinculo.empresa, vinculo.licenca, vinculo.dispositivo))
                  and p._hex(vinculo.posse_sha256), "contexto_invalido")
        self.m, self.e, self.v = migracao, emissor, vinculo
        self.lid, self.instalacao = lid, instalacao
        self._chave = migracao._chave(lid, instalacao)

    def _preparar(self, o, *, pedido=None, prova=None):
        """Chamador mantém lock da origem. Persiste terminal antes da resposta.

        Fatos da origem revogada podem ter revisão remota nova; o mapa histórico
        é confirmado pela decisão imutável, não recalculado a partir da negativa.
        A data local da propagação não representa a data histórica da revogação.
        """
        m, a, v = self.m, self.m.destino, self.v
        with a.registro.transacao(gravar=True) as d:
            a._raiz_atual(d)
            agora = a._agora(d)
            r = o["licencas"].get(self.lid)
            p._exigir(type(r) is dict and p._inteiro(o["agora"])
                      and agora >= o["agora"], "origem_indisponivel")
            f = r["fatos"]
            legado._validar_fatos(f)
            p._exigir(f["licenca"] == self.lid and f["instalacao"] == self.instalacao,
                      "instalacao_divergente")
            p._exigir(type(r["piso"]) is int and r["piso"] == 2,
                      "piso_indisponivel")
            decisao = o["decisoes"].get(r["decisao"])
            p._exigir(legado.identificador(r["decisao"]) and type(decisao) is dict
                      and decisao["estado"] == "consumida"
                      and decisao["licenca"] == self.lid
                      and decisao["evidencia"] == f["evidencia_sha256"]
                      and decisao.get("destino_confirmado") is True, "migracao_pendente")
            mapa = d["decisoes"].get(self._chave)
            p._exigir(type(mapa) is dict and mapa == decisao.get("destino_v2")
                      and mapa.keys() == {"origem", "lid", "instalacao", "decisao",
                          "fatos_sha256", "empresa", "licenca", "dispositivo", "publica", "piso"}
                      and mapa["origem"] == m.origem._registro.identidade
                      and mapa["lid"] == self.lid and mapa["instalacao"] == self.instalacao
                      and mapa["decisao"] == r["decisao"] and type(mapa["piso"]) is int
                      and mapa["piso"] == 2 and p._hex(mapa["fatos_sha256"])
                      and p._hex(mapa["publica"]), "migracao_conflitante")
            p._exigir(m._vinculo(mapa, d, f) == v, "vinculo_divergente")
            l = a._licenca(d, v.licenca)
            dispositivo = a._dispositivo(l, v.dispositivo)
            if pedido is not None:
                p._exigir(type(pedido) is PedidoReferencia
                          and pedido.autoridade == a.raiz.autoridade
                          and pedido.empresa == v.empresa and pedido.licenca == v.licenca
                          and pedido.dispositivo == v.dispositivo
                          and pedido.posse_sha256 == v.posse_sha256
                          and pedido.ativacao == dispositivo["ativacao"],
                          "vinculo_divergente")
                _verificar_sig(bytes.fromhex(dispositivo["publica"]), pedido.mensagem(), prova)
            estado = r["estado"]
            p._exigir(type(estado) is str and estado in ("ativa", "revogada", "excluida"),
                      "origem_indisponivel")
            if estado == "ativa":
                # Não exigir vigência positiva para propagar terminal conhecido.
                p._exigir(mapa == m._mapa(self.lid, self.instalacao, r, f,
                    v.empresa, v.licenca, v.dispositivo, bytes.fromhex(mapa["publica"])),
                    "migracao_conflitante")
            else:
                # B.3 não conserva instante histórico de revogação. Bloqueio
                # imediato, nunca abre uma graça a partir da observação tardia.
                a._revogar(d, v.licenca, agora)
            if a._terminal(l, agora):
                a._revogar(d, v.licenca, agora)
            terminal = l["terminal"]
        return terminal

    def _identidade(self, identidade):
        v = self.v
        p._exigir(type(identidade) is IdentidadeInstalacaoLab
                  and identidade.autoridade == self.m.destino.raiz.autoridade
                  and identidade.dispositivo == v.dispositivo, "identidade_divergente")
        identidade.publica(v.posse_sha256)

    def _renovar(self, identidade):
        """Chamador mantém origem; C.2 verifica a prova e reserva a mesma vaga."""
        a, v = self.m.destino, self.v
        desafio = a.iniciar(v.licenca, v.dispositivo)
        # Chamada direta: tempo do servidor injetado como hipótese confiável.
        # A adaptação para desafio autenticado de rede não está implementada.
        prova = identidade.responder(desafio, empresa=v.empresa, licenca=v.licenca,
                    esperado=v.posse_sha256, agora=a.relogio())
        return a.responder(desafio.nonce, prova)

    def ativar(self, identidade):
        """Bootstrap administrativo explícito. Retorna contexto, não autorização."""
        self._identidade(identidade)
        with self.m.origem._registro.transacao() as o:
            terminal = self._preparar(o)
            p._exigir(not terminal, "bloqueio_terminal")
            self._renovar(identidade)
            ctx = self.m.destino.referencia(self.v.licenca, self.v.dispositivo)
            p._exigir(not ctx.bloqueio_terminal, "bloqueio_terminal")
            return ctx

    def _cliente(self, cliente):
        v = self.v
        p._exigir(type(cliente) is ClienteAutenticadoLab
                  and cliente.raiz == self.m.destino.raiz and cliente.pin == self.e.pin
                  and all(cliente._vinculo[k] == getattr(v, k) for k in
                          ("empresa", "licenca", "dispositivo", "posse_sha256")),
                  "vinculo_divergente")

    def sincronizar(self, cliente):
        """Invalidação E.2b precede qualquer consulta, renovação ou reconciliação.

        Sob lock de origem, confere migração, propaga negativas, renova quando
        possível e atesta referência atual. Cliente persiste negativa antes
        de solicitar pacote. Não há fallback por indisponibilidade.
        """
        self._cliente(cliente)
        pacote, erro = None, None

        def consultar(pedido, prova):
            nonlocal pacote, erro
            with self.m.origem._registro.transacao() as o:
                terminal = self._preparar(o, pedido=pedido, prova=prova)
                if not terminal:
                    try:
                        pacote = asdict(self._renovar(cliente.identidade))
                    except p.Recusa as exc:
                        # Permite entregar negativa/prazo autenticado mesmo
                        # quando uma emissão comercial recusou. Não autoriza.
                        erro = exc
                return self.e.responder(pedido, prova)

        def obter_pacote(_):
            if erro is not None:
                raise erro
            p._exigir(pacote is not None, "pacote_incompleto")
            return pacote

        return cliente.sincronizar(consultar=consultar, obter_pacote=obter_pacote)

    def verificar_offline(self, cliente):
        """Integrador constatou indisponibilidade; não consulta origem/destino.

        Não há revogação instantânea offline. Validade limitada pela última
        referência/pacote e âncora volátil; não é fallback de sincronização.
        """
        self._cliente(cliente)
        return cliente.verificar_offline()
