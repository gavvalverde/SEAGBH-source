"""Fixtures fixas da SEG-01B.1. Nenhum insumo é localizado no perfil do usuário."""
import json

from .modelo import RegistroRemoto, SnapshotRemoto

AGORA = 1_797_462_400  # Instante UTC fixo, no intervalo de vigência das fixtures.


def local(lid="lab-a", **mudancas):
    return dict(id=lid, cliente="lab-titular", plano="anual", emissao="2026-01-01",
                expira="2027-01-01", chave="lab-fixture-sem-valor", status="ativa") | mudancas


def remoto(lid="lab-a", **mudancas):
    return RegistroRemoto(**(dict(id=lid, cliente="lab-titular", plano="anual",
                                  expira="2027-01-01", instalacao="lab-instalacao",
                                  estado="ativa") | mudancas))


def snapshot(*registros, revisao=1, observado_em=AGORA, autenticado=True):
    return SnapshotRemoto(revisao, observado_em, registros, autenticado)


def bytes_historico(registros):
    return json.dumps(registros, ensure_ascii=True, indent=2).encode("ascii")
