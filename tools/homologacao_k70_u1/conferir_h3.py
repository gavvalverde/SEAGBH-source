"""H3A: conferência somente leitura do estado final do ensaio nominal.

Não inicia executáveis, não atesta isolamento de rede e não autoriza H3.
Os hashes esperados vêm da revisão independente dos artefatos desta rodada.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from tools.homologacao_k70_u1 import preparar

PRODUTO = "SEAGBH-HML-K70-U1"
NOME = PRODUTO + ".exe"
EVENTOS = {"iniciou": ("anterior", "0.0.1-hml"),
           "agendando": ("anterior", "0.0.1-hml"),
           "auxiliar": ("anterior", "0.0.1-hml"),
           "reiniciou": ("candidata", "0.0.2-hml")}
LIMITE = 1024 * 1024 * 1024


def _objeto(pares):
    dados = {}
    for chave, valor in pares:
        if chave in dados:
            raise ValueError("campo JSON duplicado")
        dados[chave] = valor
    return dados


def _json(caminho):
    preparar._exigir_tipo(caminho, diretorio=False)
    with caminho.open("rb") as arquivo:
        bruto = arquivo.read(2049)
    if len(bruto) > 2048:
        raise ValueError("registro acima do limite")
    dados = json.loads(bruto, object_pairs_hook=_objeto)
    if not isinstance(dados, dict):
        raise ValueError("registro inválido")
    return dados


def _conferir_binario(caminho, esperado):
    preparar._exigir_tipo(caminho, diretorio=False)
    digest = sha256()
    total = 0
    with caminho.open("rb") as arquivo:
        while bloco := arquivo.read(65536):
            total += len(bloco)
            if total > LIMITE:
                raise ValueError("binário acima do limite")
            digest.update(bloco)
    if not total or digest.hexdigest() != esperado:
        raise ValueError("hash do binário divergente")


def conferir(laboratorio, anterior, candidata):
    """Valida somente a pós-condição nominal em laboratório encerrado.

    Pressupõe diretório privado, sem escritores e evidência externa da
    execução. Registros locais não constituem prova autenticada de processos.
    """
    if any(not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h)
           for h in (anterior, candidata)) or anterior == candidata:
        raise ValueError("referências de hash inválidas")
    if not re.fullmatch(r"seagbh-hml-k70-u1-[0-9a-f]{32}", laboratorio.name):
        raise ValueError("nome do laboratório inválido")
    preparar._conferir_diretorio(laboratorio)
    nomes = {p.name for p in laboratorio.iterdir()}
    areas = {n for n in nomes if re.fullmatch(r"\.seagbh-atualizacao-[0-9a-f]{32}", n)}
    if len(areas) != 1:
        raise ValueError("esperada uma única área de instalação")
    area = laboratorio / next(iter(areas))
    preparar._conferir_diretorio(area)
    preparar._conferir_nomes(area, {"worker.exe", "anterior.exe", "pedido.json"})

    fixos = {NOME, "candidato.bin", "laboratorio.json", area.name}
    registros = {}
    pids = set()
    extracoes = set()
    for nome in sorted(nomes - fixos):
        m = re.fullmatch(r"(iniciou|agendando|auxiliar|reiniciou)-([1-9][0-9]{0,9})\.json", nome)
        if not m or m[1] in registros:
            raise ValueError("entrada ou evento inesperado")
        evento, pid = m[1], int(m[2])
        variante, versao = EVENTOS[evento]
        dados = _json(laboratorio / nome)
        if (set(dados) != {"produto", "variante", "versao", "evento", "pid", "ppid", "extracao"}
                or dados["produto"] != PRODUTO or dados["variante"] != variante
                or dados["versao"] != versao or dados["evento"] != evento
                or type(dados["pid"]) is not int or dados["pid"] != pid
                or type(dados["ppid"]) is not int or not 0 < dados["ppid"] <= 0xFFFFFFFF
                or not 0 < pid <= 0xFFFFFFFF or dados["ppid"] == pid
                or not isinstance(dados["extracao"], str)
                or not re.fullmatch(r"_MEI[0-9]+", dados["extracao"])):
            raise ValueError("registro de processo divergente")
        if pid in pids or dados["extracao"] in extracoes:
            raise ValueError("PID ou extração repetidos")
        pids.add(pid)
        extracoes.add(dados["extracao"])
        registros[evento] = dados
    if set(registros) != set(EVENTOS) or not fixos <= nomes:
        raise ValueError("evidência nominal incompleta")

    if _json(laboratorio / "laboratorio.json") != {
            "produto": PRODUTO, "anterior": anterior, "candidata": candidata}:
        raise ValueError("manifesto diverge das referências externas")
    if _json(area / "pedido.json") != {
            "nome": NOME, "anterior": anterior, "esperado": candidata}:
        raise ValueError("pedido diverge das referências externas")
    for caminho, esperado in ((laboratorio / NOME, candidata),
                              (laboratorio / "candidato.bin", candidata),
                              (area / "worker.exe", anterior),
                              (area / "anterior.exe", anterior)):
        _conferir_binario(caminho, esperado)
    return {"estado": "pos_condicao_nominal_conferida",
            "anterior": anterior, "candidata": candidata,
            "eventos": len(registros), "binarios": 4}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("laboratorio", type=Path)
    parser.add_argument("anterior")
    parser.add_argument("candidata")
    args = parser.parse_args()
    try:
        resultado = conferir(args.laboratorio, args.anterior, args.candidata)
    except (OSError, ValueError, RecursionError):
        parser.exit(1, "Pós-condição recusada; preserve o laboratório para investigação.\n")
    print(json.dumps(resultado, sort_keys=True))


if __name__ == "__main__":
    main()
