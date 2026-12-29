# K70-U1 H2B: compilação e inventário sintéticos

Autorização do mantenedor para ampliar a CI de homologação. Base: `99e2df1e2a97b768eaa7f572e0566c6fb2ab3acc`. A H2A continua como pré-requisito da H2B.

O job H2B usa Windows 2022 descartável, CPython 3.12 x64, checkout sem credenciais persistidas e permissão somente de leitura. A raiz exclusiva no perfil local (LOCALAPPDATA) exige NTFS, ancestrais confiáveis e DACL privada. O preparador original confere os insumos e pins; os dois builds usam apenas a entrada protegida --construir. O lock existente é conferido antes do download; wheels são obtidos do PyPI com hashes e instalados offline em venv exclusiva. Nenhum pin é recalculado. O PATH de build é restrito à venv, CPython e Windows. Cada origem em TOC deve pertencer ao pacote sintético, CPython, PyInstaller verificado, System32 ou intermediários do build. A compilação inicial bem-sucedida revelou DLLs do runtime C resolvidas a partir do JDK do runner; esse inventário não foi aprovado para execução. A CI agora recusa origens externas. O primeiro job H2B recusou a ancestralidade de RUNNER_TEMP (proprietario_ou_acl_insegura); a nova localização preserva integralmente o validador de ACL e não modifica permissões de ancestrais.

A CI registra versões, SHA-256, tamanho, inventário recursivo de cada arquivo e TOCs. Não executa os binários, não envia artefatos, não cria release e não consulta Firebase ou históricos. A saída de rede necessária para dependências não caracteriza uma VM offline.

## Gate de revisão

A CI verde prova a compilação e a coleta de inventários, não a aprovação automática do conteúdo. Conferir nos logs as fontes e todos os membros, inclusive PYZ, contra o inventário H2A e dependências verificadas. Rejeitar conteúdo inesperado, módulos operacionais ou recursos privados. Registrar os dois hashes e o commit. Os binários são efêmeros, não distribuíveis e não são reutilizados em outra execução.

A H3 deve reconstruir e verificar novamente os próprios artefatos antes de qualquer execução, em ambiente descartável com isolamento de rede comprovado. A aprovação H2B não autoriza execução de binário novo sem nova inspeção. Ensaios posteriores incluem processo auxiliar independente, substituição, backup, reinício, integridade, bloqueio e recuperação. A homologação do produto completo e do parque instalado continua separada.
