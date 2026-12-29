# K70-U1 H3A — contrato de evidência nominal

Base: `a2d64f2694d819f99e956f1a47edb4e062922401` (PR #144 integrado). H2B compilou e inventariou dois artefatos efêmeros; não os executou. Este passo acrescenta apenas um verificador de pós-condição e testes com bytes inertes. Não altera o instalador, lançador, pins ou workflows.

## Gate de execução H3

O runner GitHub conectado **não** satisfaz o requisito offline. Antes de executar qualquer binário, é necessário um operador com VM Windows descartável, NTFS local, conta dedicada, snapshot recuperável, nenhum dado/credencial real, nenhuma pasta compartilhada, encaminhamento de portas ou dispositivos de rede conectados. Comprovar o isolamento no hipervisor e registrar a evidência sanitizada; uma falha de ping ou uma declaração do guest não prova isolamento. Manter a rede desconectada até desligamento e descarte; não confiar apenas em variáveis de ambiente.

Reconstruir os dois artefatos seguindo H2A/H2B com wheels verificados previamente, instalação offline e PATH restrito. Conferir novamente TOCs, origens, PYZ e CArchive dos próprios executáveis a testar; rejeitar qualquer componente inesperado. Registrar seus SHA-256 distintos e revisão do conteúdo antes de execução. Não reutilizar os hashes de #144 como referência dos novos builds. Não alterar pins. O procedimento de build local protegido está em H2A; o script construir_ci.py é exclusivo da CI e não é a entrada offline.

## Caso nominal

Em raiz local privada, criar um laboratório novo com nome `seagbh-hml-k70-u1-<32 hex minúsculos>`. Usar os nomes, manifesto e comandos de H2A. Conferir ACLs efetivas do diretório, ancestrais e artefatos. Copiar os binários revisados para `SEAGBH-HML-K70-U1.exe` (anterior) e `candidato.bin` (candidata), conferir as cópias pelos hashes externos e criar o manifesto laboratorio.json. Sem concorrência ou outros escritores.

1. Iniciar a variante anterior sem argumentos; observar encerramento bem-sucedido e evento iniciou.
2. Iniciar novamente com --agendar. Observar PID/PPID, árvore de processos do bootloader, saída do pai, auxiliar independente, substituição e reinício. Não confundir PID do bootloader onefile com o PID Python registrado pela fixture. Registrar evidência do processo e término de todos os filhos por ferramenta do sistema, com limite de espera explícito (por exemplo 180 segundos). Tempo esgotado ou caixa modal de erro significa ensaio não aprovado; preservar a VM e diagnosticar.
3. Com todos os processos encerrados e sem escritores, conferir a pós-condição com os hashes da revisão independente, a partir do checkout revisado:
   
   `python -B -m tools.homologacao_k70_u1.conferir_h3 <laboratorio-absoluto> <sha-anterior> <sha-candidata>`
4. O verificador exige quatro eventos únicos com identidade, nome, PID e extração coerentes; destino e candidato original com hash candidato; worker e backup com hash anterior; pedido e manifesto coerentes com referências externas; ausência de trava, resultado de falha, snapshot candidato residual e arquivos extras. Não executa nenhum binário nem remove arquivos. Uma recusa exige investigação, não ajuste do registro. O relatório é somente a pós-condição nominal, não uma aprovação automática de H3.

Os eventos são registros locais da fixture, não telemetria autenticada. PIDs e extrações distintos são evidência complementar, não prova de independência ou de ordem temporal; verificar a observação externa. O verificador pressupõe controle exclusivo da raiz e não autentica o operador, nem prova ACLs, origem dos binários, ausência de rede ou ausência de concorrência. Não aplicar a históricos ou pastas operacionais.

## Casos negativos (laboratórios novos, separados)

| Cenário | Evidência necessária |
| --- | --- |
| Candidato adulterado após preparação | Recusa, alvo anterior íntegro, nenhum reinício candidato. |
| Alvo bloqueado por handle sem compartilhamento de exclusão | Tentativas limitadas, falha explícita se bloqueio persistir, alvo anterior preservado, sem reinício, snapshot preservado para diagnóstico. |
| Trava preexistente | Recusa sem substituir; trava original não removida; nenhum reinício. |
| Interrupção do worker antes/depois da troca | Registrar fase e estado dos arquivos; não presumir recuperação automática, nunca sobrescrever alvo divergente. |
| Alvo ausente após falha de ReplaceFileW | Verificar recuperação apenas se backup íntegro e destino realmente ausente; a unidade de teste simulada não comprova ocorrência física dessa falha. |
| Falha de reinício | Preservar destino candidato e backup anterior; registrar falha e plano de recuperação controlada. |

Não editar a fixture nem forjar eventos para obter resultado. A verificação nominal não é reutilizável como aceite dos casos negativos. Para falhas que não possam ser produzidas de modo controlado no Windows, registrar lacuna de evidência em vez de declarar aprovação. Não automatizar encerramento forçado ou cliques em diálogos do produto real. A H3 continuará pendente até a evidência de execução offline e dos cenários aplicáveis; a homologação do produto completo e a issue #70 permanecem abertas.

## Testes deste passo

A suíte existente tests.unit.test_homologacao_k70_u1 inclui testes inertes de pós-condição, adulteração, resíduos, eventos, pedido e hardlink. A CI H2A/H2B continua sem executar binários sintéticos.
