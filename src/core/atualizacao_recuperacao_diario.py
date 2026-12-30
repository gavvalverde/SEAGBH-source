"""K70-U2C3B2C1: diagnostico de recuperacao; nenhuma E/S ou autorizacao."""
from enum import Enum

from .atualizacao_ancora import AncoraObservada, MarcoDiario, comparar_ancora, _hex
from .atualizacao_armazenamento import IdentidadeArmazenamento


class ResultadoRecuperacaoDiario(Enum):
    COINCIDENTE = "coincidente"
    SEM_MARCO = "sem_marco"
    ANCORA_INDISPONIVEL = "ancora_indisponivel"
    ANCORA_ALTERADA = "ancora_alterada"
    VINCULO_DIVERGENTE = "vinculo_divergente"
    LOCAL_ANTERIOR = "local_anterior"
    LOCAL_ADIANTADO = "local_adiantado"
    HISTORICO_DIVERGENTE = "historico_divergente"


def avaliar_recuperacao(*, inscricao, identidade_esperada, identidade_antes,
                         identidade_depois, ancora_antes, ancora_depois, recuperado):
    """Classifica evidencias, nunca recupera o original ou autoriza instalacao.

    Identidade esperada e inscricao sao vinculadas por autoridade externa.
    As duas observacoes devem ser autenticadas, atuais e obtidas sob exclusao
    do ciclo, antes/depois do ensaio. O marco recuperado deve ser do replay
    integral de copia descartavel do mesmo conjunto banco+journal. Nenhuma
    dessas precondicoes de proveniencia e demonstrada por este modelo puro.
    COINCIDENTE significa apenas igualdade; nao autoriza substituir o banco,
    remover residuos, avancar a ancora ou liberar uma transacao pendente.
    """
    if (not _hex(inscricao, 32) or inscricao == "0" * 32
            or type(identidade_esperada) is not IdentidadeArmazenamento
            or any(i is not None and type(i) is not IdentidadeArmazenamento
                   for i in (identidade_antes, identidade_depois))
            or any(a is not None and type(a) is not AncoraObservada
                   for a in (ancora_antes, ancora_depois))
            or (recuperado is not None and type(recuperado) is not MarcoDiario)):
        raise ValueError("evidencia_recuperacao")
    r = ResultadoRecuperacaoDiario
    if identidade_antes != identidade_esperada or identidade_depois != identidade_esperada:
        return r.VINCULO_DIVERGENTE
    if ancora_antes is None or ancora_depois is None:
        return r.ANCORA_INDISPONIVEL
    if ancora_antes.inscricao != inscricao or ancora_depois.inscricao != inscricao:
        return r.VINCULO_DIVERGENTE
    if ancora_antes != ancora_depois:
        return r.ANCORA_ALTERADA
    if recuperado is None:
        return r.SEM_MARCO
    return r(comparar_ancora(inscricao, recuperado, ancora_depois).value)
