"""Identidade Ed25519 persistente, experimental e independente do legado."""
import json
import os
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src.core._pasta_historico import PastaHistorico, caminho_privado
from tools.licenciamento_v2 import protocolo as p
from tools.licenciamento_v2.dpapi import DPAPIUsuario
from tools.licenciamento_v2.autoridade_lab import Desafio

_NOME = "identidade-v2.protegida"
_HEADER = b"EQID2\0"
_DOMINIO = b"Equipalvo/lab/v2/prova-posse\0"
_MAX = 16384


class IdentidadeInstalacaoLab:
    """O dispositivo e digest esperado vêm de provisionamento confiável externo.

    Provedor substituível explicitamente para fixtures; padrão DPAPI de usuário.
    Não gera outra chave em leitura, erro de descriptografia ou perda de arquivo.
    """

    def __init__(self, pasta, *, autoridade, dispositivo, protetor=None):
        p._exigir(p._uuid(autoridade) and p._uuid(dispositivo), "identidade_invalida")
        try:
            self.pasta = caminho_privado(pasta)
        except (TypeError, ValueError):
            raise p.Recusa("caminho_inseguro") from None
        self.autoridade, self.dispositivo = autoridade, dispositivo
        self.protetor = DPAPIUsuario() if protetor is None else protetor
        self._entropia = b"Equipalvo/identidade/v2\0" + p._canonico({
            "autoridade": autoridade, "dispositivo": dispositivo})

    def provisionar(self):
        """Ação explícita inicial, sem sobrescrita. Retorna somente chave pública.

        O arquivo é exclusivo: interrupção deixa arquivo inválido, nunca autoriza
        recriação automática. O integrador precisa cadastrar o digest na autoridade.
        """
        try:
            area = PastaHistorico(self.pasta, criar=True)
            p._exigir(area.arquivo(_NOME) is None, "identidade_existente")
            chave = Ed25519PrivateKey.generate()
            blob = self.protetor.proteger(chave.private_bytes_raw(), self._entropia)
            p._exigir(type(blob) is bytes and 0 < len(blob) <= _MAX,
                      "protecao_invalida")
            # Confirma roundtrip antes de publicar; jamais escreve a chave em claro.
            p._exigir(self.protetor.desproteger(blob, self._entropia) == chave.private_bytes_raw(),
                      "protecao_invalida")
            fd = os.open(area.pasta / _NOME, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as arq:
                arq.write(_HEADER + blob)
                arq.flush()
                os.fsync(arq.fileno())
            publica = chave.public_key().public_bytes_raw()
            p._exigir(self.publica(p._digest(publica)) == publica, "identidade_divergente")
            return publica
        except (OSError, ValueError) as exc:
            if isinstance(exc, p.Recusa):
                raise
            raise p.Recusa("identidade_indisponivel") from None

    def _carregar(self, esperado):
        p._exigir(p._hex(esperado), "referencia_ausente")
        try:
            area = PastaHistorico(self.pasta)
            info = area.arquivo(_NOME)
            p._exigir(info is not None and len(_HEADER) < info.st_size <= len(_HEADER)+_MAX,
                      "identidade_indisponivel")
            with (area.pasta / _NOME).open("rb") as arq:
                dados = arq.read(len(_HEADER)+_MAX+1)
            p._exigir(dados.startswith(_HEADER) and len(_HEADER) < len(dados) <= len(_HEADER)+_MAX,
                      "identidade_invalida")
            bruto = self.protetor.desproteger(dados[len(_HEADER):], self._entropia)
            p._exigir(type(bruto) is bytes and len(bruto) == 32, "identidade_invalida")
            chave = Ed25519PrivateKey.from_private_bytes(bruto)
            p._exigir(p._digest(chave.public_key().public_bytes_raw()) == esperado,
                      "identidade_divergente")
            return chave
        except (OSError, ValueError) as exc:
            if isinstance(exc, p.Recusa):
                raise
            raise p.Recusa("identidade_indisponivel") from None

    def publica(self, esperado):
        return self._carregar(esperado).public_key().public_bytes_raw()

    def responder(self, desafio, *, empresa, licenca, esperado, agora):
        """Assina exclusivamente desafio do contrato C.1, não mensagens arbitrárias."""
        p._exigir(type(desafio) is Desafio and p._hex(desafio.nonce)
                  and type(desafio.mensagem) is bytes and len(desafio.mensagem) <= 2048
                  and desafio.mensagem.startswith(_DOMINIO)
                  and p._inteiro(agora), "desafio_invalido")
        corpo = desafio.mensagem[len(_DOMINIO):]
        try:
            n = json.loads(corpo.decode("ascii"), object_pairs_hook=p._pares,
                           parse_float=p._numero, parse_constant=p._numero)
            p._exigir(type(n) is dict and n.keys() == {
                "autoridade", "nonce", "empresa", "licenca", "dispositivo",
                "posse_sha256", "confianca", "inicio", "fim"
            } and p._canonico(n) == corpo, "desafio_invalido")
            p._exigir(p._uuid(empresa) and p._uuid(licenca) and p._hex(esperado)
                      and n["autoridade"] == self.autoridade and n["nonce"] == desafio.nonce
                      and n["empresa"] == empresa and n["licenca"] == licenca
                      and n["dispositivo"] == self.dispositivo and n["posse_sha256"] == esperado
                      and p._hex(n["confianca"]) and p._inteiro(n["inicio"])
                      and p._inteiro(n["fim"]) and n["inicio"] <= agora < n["fim"]
                      and 0 < n["fim"]-n["inicio"] <= 60, "desafio_invalido")
        except p.Recusa:
            raise
        except (ValueError, RecursionError):
            raise p.Recusa("desafio_invalido") from None
        return self._carregar(esperado).sign(desafio.mensagem)

    def assinar_pedido_referencia(self, pedido, *, empresa, licenca, ativacao, esperado):
        """Domínio dedicado à consulta E.2a, sem assinatura de bytes arbitrários."""
        from tools.licenciamento_v2.referencia_lab import PedidoReferencia

        p._exigir(type(pedido) is PedidoReferencia and pedido.autoridade == self.autoridade
                  and pedido.dispositivo == self.dispositivo and pedido.empresa == empresa
                  and pedido.licenca == licenca and pedido.ativacao == ativacao
                  and pedido.posse_sha256 == esperado, "pedido_divergente")
        return self._carregar(esperado).sign(pedido.mensagem())
