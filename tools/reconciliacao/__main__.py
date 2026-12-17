"""python -B -m tools.reconciliacao executa um cenário sintético descartável."""
import json
import os
from pathlib import Path
import tempfile

from src.core.historico_licencas import HistoricoLicencas

from .armazenamento import ReconciliacaoLaboratorio, importar_historico_sintetico, preparar_evidencia
from .fixtures import AGORA, bytes_historico, local, remoto, snapshot
from .modelo import ConfirmacaoSimulada


def main():
    try:
        base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
        with tempfile.TemporaryDirectory(prefix="equipalvo-reconciliacao-lab-", dir=base) as tmp:
            pasta = Path(tmp)
            historico = HistoricoLicencas(pasta / "origens")
            importar_historico_sintetico(
                historico, ativos=bytes_historico([local(), local("lab-b")]),
                excluidos=bytes_historico([local("lab-c")]),
            )
            simulado = snapshot(remoto(), remoto("lab-b", estado="revogada"), remoto("lab-c"))
            referencia = {"revisao_lote": 1, "agora": AGORA}
            previa = preparar_evidencia(historico, simulado, **referencia)
            item = next(c for c in previa.casos if c.id == "lab-a")
            aprovacao = ConfirmacaoSimulada(item.id, previa.revisao, item.evidencia_sha256, "aprovar")
            resultado = ReconciliacaoLaboratorio(pasta / "derivado").processar(
                historico, simulado, (aprovacao,), **referencia,
            )
        print(json.dumps(resultado, ensure_ascii=True))
    except Exception:
        print('{"codigo":"laboratorio_indisponivel"}')
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
