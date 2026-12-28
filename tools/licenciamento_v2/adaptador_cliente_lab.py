"""Fronteira experimental: chamada direta confiável, não transporte remoto."""
from dataclasses import asdict

from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.autoridade_lab import AutoridadeLicenciamentoLab
from tools.licenciamento_v2.cliente_lab import ClienteLicenciamentoLab
from tools.licenciamento_v2.identidade_lab import IdentidadeInstalacaoLab


def verificar_por_protocolo(*, piso, legado, v2):
    """Piso externo confiável obrigatório; nunca inferido do cache ou da falha.

    Seleciona exatamente um caminho. Nenhuma exceção/recusa v2 aciona legado.
    Não é um mecanismo de armazenamento do piso global.
    """
    p._exigir(type(piso) is int and piso in (1, 2), "piso_indisponivel")
    return (v2 if piso == 2 else legado)()


class AdaptadorClienteLab:
    """Renovação de ativação existente, sem bootstrap administrativo ou rede."""

    def __init__(self, cliente, identidade, autoridade):
        p._exigir(type(cliente) is ClienteLicenciamentoLab
                  and type(identidade) is IdentidadeInstalacaoLab
                  and type(autoridade) is AutoridadeLicenciamentoLab
                  and cliente.raiz == autoridade.raiz
                  and identidade.autoridade == cliente.raiz.autoridade
                  and identidade.dispositivo == cliente._identidade["dispositivo"],
                  "identidade_divergente")
        self.cliente, self.identidade, self.autoridade = cliente, identidade, autoridade

    def renovar(self):
        """Recusa de autoridade, falha de chave ou persistência não vira offline.

        A tentativa online primeiro invalida o cache de modo durável.
        Uma perda de resposta pode exigir renovar novamente a mesma vaga.
        """
        c = self.cliente
        c.invalidar_cache()
        v = c._identidade
        self.identidade.publica(v["posse_sha256"])
        try:
            desafio = self.autoridade.iniciar(v["licenca"], v["dispositivo"])
            sig = self.identidade.responder(desafio, empresa=v["empresa"],
                    licenca=v["licenca"], esperado=v["posse_sha256"], agora=c.relogio())
            pacote = self.autoridade.responder(desafio.nonce, sig)
        except p.Recusa:
            # Uma negativa autoritativa pode ser registrada mesmo sem assinador.
            # Se a referência também estiver indisponível, o cache já foi invalidado.
            ref = self.autoridade.referencia(v["licenca"], v["dispositivo"])
            if ref.bloqueio_terminal:
                c.sincronizar(referencia=ref)
            raise
        ref = self.autoridade.referencia(v["licenca"], v["dispositivo"])
        return c.sincronizar(referencia=ref, **asdict(pacote))

    def verificar_offline(self):
        """Somente por decisão explícita de indisponibilidade do integrador."""
        self.identidade.publica(self.cliente._identidade["posse_sha256"])
        return self.cliente.verificar_offline()
