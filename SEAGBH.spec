# -*- mode: python ; coding: utf-8 -*-
"""Distribuição oficial. A ausência de plano revisado bloqueia antes da Analysis."""
from pathlib import Path
import sys

from PyInstaller.config import CONF

raiz = Path(SPECPATH)
sys.path.insert(0, str(raiz))
from tools.distribuicao.fluxo import construir
from tools.distribuicao.politica import Recusa

try:
    construir(raiz, Analysis, PYZ, EXE, CONF)
except Recusa as erro:
    raise SystemExit(f"SEG-01A: {erro}") from None
except Exception:
    raise SystemExit("SEG-01A: inspecao_indisponivel") from None
