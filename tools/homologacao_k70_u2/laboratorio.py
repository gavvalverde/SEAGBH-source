"""Laboratório TUF K70-U2B. Exclusivamente memória e dados descartáveis."""
from pathlib import Path

from tuf.api import exceptions
from tuf.ngclient import Updater
from tuf.ngclient.fetcher import FetcherInterface

from core.atualizacao_autenticidade import avaliar_contrato

METADADOS = "https://tuf.example.invalid/metadata/"
ALVOS = "https://tuf.example.invalid/targets/"


class TransporteSintetico(FetcherInterface):
    """Nunca usa DNS, sockets, HTTP ou arquivos fornecidos pelo servidor."""

    def __init__(self, objetos):
        self.objetos = dict(objetos)
        self.consultas = []

    def _fetch(self, url):
        self.consultas.append(url)
        if url not in self.objetos:
            raise exceptions.DownloadHTTPError("objeto sintético ausente", 404)
        return iter((self.objetos[url],))


def cliente_sintetico(cache, raiz_confiavel, transporte):
    """O cache deve ser temporário e exclusivo de um único cliente de teste.

    None só é usado no teste de replay com o cache da mesma fixture;
    não é uma política de bootstrap para o produto.
    """
    if type(transporte) is not TransporteSintetico:
        raise ValueError("transporte fora do laboratório")
    return Updater(str(cache), METADADOS, target_base_url=ALVOS,
                   fetcher=transporte, bootstrap=raiz_confiavel)


def consultar_e_verificar(cliente, *, escopo, piso, caminho, pasta):
    """Experimento, não autorização de instalação nem persistência do piso."""
    cliente.refresh()
    alvo = cliente.get_targetinfo(caminho)
    if alvo is None:
        raise ValueError("alvo_ausente")
    candidato = avaliar_contrato(
        escopo=escopo, caminho_esperado=caminho, piso=piso,
        caminho=alvo.path, comprimento=alvo.length,
        sha256=alvo.hashes.get("sha256"), custom=alvo.custom,
    )
    # Somente dados inertes, em destino fixo novo da área descartável.
    destino = Path(pasta) / "fixture.bin"
    if destino.exists() or destino.is_symlink():
        raise ValueError("destino_existente")
    cliente.download_target(alvo, filepath=str(destino))
    return candidato, destino
