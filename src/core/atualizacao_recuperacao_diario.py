"""K70-U2C3B2C1: diagnostico de recuperacao; nenhuma E/S ou autorizacao."""
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json

from .atualizacao_ancora import AncoraObservada, MarcoDiario, comparar_ancora, _hex
from .atualizacao_armazenamento import IdentidadeArmazenamento
from .atualizacao_autenticidade import EscopoAtualizacao, _caminho_alvo, _inteiro
from .atualizacao_captura import CapturaDiario
from .atualizacao_journal import EstruturaJournal, analisar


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


@dataclass(frozen=True, slots=True)
class EvidenciaCaptura:
    sha256_evidencia: str
    estrutura: EstruturaJournal


@dataclass(frozen=True, slots=True)
class MarcoRecuperadoVinculado:
    """Declaracao do executor confiavel; nao prova que houve recuperacao."""
    sha256_evidencia: str
    marco: MarcoDiario

    def __post_init__(self):
        if not _hex(self.sha256_evidencia, 64) or type(self.marco) is not MarcoDiario:
            raise ValueError("marco_vinculado")


def vincular_captura(*, inscricao, identidade_esperada, escopo, caminho, captura):
    """Reanalisa bytes C2 via C3; resumo canonico para custodia previa ao ensaio.

    O resumo nao autentica a origem, nao e segredo e nao autoriza recuperacao.
    A referencia deve ser conservada por autoridade confiavel separadamente
    dos dados que serao analisados, sem reinscricao automatica.
    """
    if (not _hex(inscricao, 32) or inscricao == "0" * 32
            or type(identidade_esperada) is not IdentidadeArmazenamento
            or type(escopo) is not EscopoAtualizacao or not _caminho_alvo(caminho)
            or type(captura) is not CapturaDiario
            or type(captura.identidade) is not IdentidadeArmazenamento):
        raise ValueError("evidencia_captura")
    i = captura.identidade
    if (i != identidade_esperada or not _inteiro(captura.id_journal, 1, 2**64 - 1)
            or captura.id_journal in (i.diretorio, i.trava, i.diario)):
        raise ValueError("vinculo_captura")
    e = analisar(captura.banco, captura.journal)
    dados = [inscricao, [i.nome, i.sid, i.volume, i.diretorio, i.trava, i.diario],
             [escopo.produto, escopo.canal, escopo.plataforma, escopo.arquitetura], caminho,
             captura.id_journal, [len(captura.banco), e.sha256_banco],
             [len(captura.journal), e.sha256_journal],
             [e.pagina, e.setor, e.paginas_originais, e.segmentos, e.registros]]
    canonico = json.dumps(dados, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    digest = sha256(b"equipalvo:evidencia-recuperacao:v1\n" + canonico.encode("ascii")).hexdigest()
    return EvidenciaCaptura(digest, e)


def avaliar_evidencias(*, inscricao, identidade_esperada, escopo, caminho, captura,
                       sha256_esperado, identidade_depois, ancora_antes, ancora_depois,
                       recuperado):
    """Correlaciona C2/C3/C1; nao recebe laudo estrutural pronto nem abre SQLite.

    sha256_esperado vem da custodia anterior ao ensaio. O executor isolado e
    confiavel deve declarar o digest da entrada efetivamente usada no replay.
    Este modelo nao autentica o executor, a custodia ou a ancora, nao vincula
    causalmente o marco a bytes recuperados e nao mantem exclusao/fencing.
    COINCIDENTE permanece apenas diagnostico, nunca permissao operacional.
    """
    if (not _hex(sha256_esperado, 64)
            or (recuperado is not None and type(recuperado) is not MarcoRecuperadoVinculado)
            or (identidade_depois is not None and type(identidade_depois) is not IdentidadeArmazenamento)
            or any(a is not None and type(a) is not AncoraObservada for a in (ancora_antes, ancora_depois))):
        raise ValueError("evidencia_recuperacao")
    evidencia = vincular_captura(inscricao=inscricao, identidade_esperada=identidade_esperada,
                                 escopo=escopo, caminho=caminho, captura=captura)
    r = ResultadoRecuperacaoDiario
    if (evidencia.sha256_evidencia != sha256_esperado
            or (recuperado is not None and recuperado.sha256_evidencia != sha256_esperado)):
        return r.VINCULO_DIVERGENTE
    marco = None if recuperado is None else recuperado.marco
    marcos = [a.marco for a in (ancora_antes, ancora_depois) if a is not None]
    if marco is not None:
        marcos.append(marco)
    if any(m.piso.escopo != escopo or m.caminho != caminho for m in marcos):
        return r.VINCULO_DIVERGENTE
    return avaliar_recuperacao(inscricao=inscricao, identidade_esperada=identidade_esperada,
                               identidade_antes=captura.identidade, identidade_depois=identidade_depois,
                               ancora_antes=ancora_antes, ancora_depois=ancora_depois, recuperado=marco)
