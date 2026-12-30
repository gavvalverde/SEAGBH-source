# K70-U2C1 — Modelo transacional de atualização

Base: `389ac7a8c450d98c54210ddba84d57ddac3fde5d`. Complementa [U2A](atualizacao-autenticidade-u2a.md) e [U2B](atualizacao-autenticidade-u2b.md). A CI pós-merge U2B (52756210475) concluiu 23/23 por plataforma e 52756210525 protegeu o histórico. Nenhuma alteração no atualizador, banco operacional, Firebase, ACL, dependências ou workflows.

## Decisão e limites

`src/core/atualizacao_transacao.py` é uma máquina de estados imutável, sem I/O ou autorização. O piso e a transação pendente são a unidade indivisível de persistência futura; o chamador confiável deve obter observações dos mesmos bytes protegidos, validar TUF, Authenticode, identidade do publicador, relógio e política de recuperação. Objetos Python, inclusive AlvoCandidato e IdentidadeBytes, não provam autenticidade. Não tratar ausência ou corrupção de armazenamento como bootstrap, nem erro de leitura como ausência de arquivo.

O estado contém escopo, caminho lógico esperado, piso, identidade (comprimento e SHA-256) da instalação anterior confirmada e no máximo uma transação pendente. A identidade da transação é um identificador opaco de 128 bits não nulo, piso anterior, bytes anteriores e alvo candidato completo. A camada persistente deve gerar UUID aleatório, garantir unicidade histórica, exclusão mútua e compare-and-swap da revisão de estado; a máquina pura não serializa concorrência nem impede fabricação/replay de estados antigos por um chamador. O caminho é identidade lógica, nunca caminho de disco. Nesta etapa recusa candidatos com o mesmo SHA-256 da instalação (no-op conservador; futura política explícita se necessário).

## Sequência

1. Selecionar e autenticar alvo, baixar e verificar todos os hashes, validar Authenticode e identidade sobre snapshot protegido; confirmar identidade anterior sob exclusão mútua. Seleção isolada não avança piso.
2. `preparar` propõe o registro pendente e eleva o piso para a sequência do candidato. A futura camada deve gravar ambos na mesma transação durável antes de qualquer substituição. Não usar resultado não confirmado pelo commit. Revalidar bytes e política antes da ação física.
3. Com registro pendente, nenhum novo alvo é aceito, nem mesmo sequência superior. Retomada exige o registro completo persistido, não apenas uma sequência ou UUID. `avaliar_recuperacao` classifica observações sem executar ações.
4. `encerrar` só propõe confirmação se a identidade candidata e o backup anterior forem constatados; encerramento com anterior exige que o anterior esteja efetivamente instalado. Decisão de saúde/restart, consentimento e verificação externa continuam necessárias. Não fechar antes de observar a restauração. O piso permanece elevado mesmo após desistência ou rollback local. Após fechamento, aquele registro não pode ser retomado; publicar bytes antigos como nova sequência autenticada é diferente de rollback local.

| Instalado | Backup | Snapshot | Classificação |
| --- | --- | --- | --- |
| Anterior | Ausente/anterior | Candidato | Repetir somente a mesma transação, após nova validação |
| Anterior | Ausente/anterior | Ausente | Anterior presente |
| Candidato | Anterior | Candidato/ausente | Candidato presente; confirmar apenas com gates externos |
| Ausente | Anterior | Candidato/ausente | Restaurar anterior mediante recuperação controlada |
| Qualquer combinação inesperada | | | Intervenção, sem autorização automática |

## Entregas seguintes

- U2C2: armazenamento separado do banco de negócio e de seus backups, esquema versionado, bootstrap explícito, estado ausente/corrompido falha fechada, transação SQLite ou equivalente, CAS, IDs não reutilizáveis, concorrência entre processos, testes de falha de commit e recuperação. Distinguir atomicidade do estado de atomicidade entre DB e arquivos; ledger durável antecede troca e sobrevive a interrupções. Não recriar silenciosamente.
- U2C3: definir autoridade de inicialização/migração, ACL e diretório privado inclusive ancestrais, handles e proteção contra reparse/hardlink, locking do cache TUF e do instalador, verificação de identidade dos snapshots. ACL não protege contra administrador ou restauração de imagem inteira: ameaça de rollback físico exige âncora monotônica independente ou procedimento de recuperação aprovado. Sem garantia dessa âncora, declarar limite e não ativar produção. Testar identidade distinta, reboot e falha de energia em ambiente apropriado.
- U2D e integração: Authenticode, revalidação de política/tempo antes de ação ou retomada, observação de saúde do novo binário, limpeza após encerramento durável, homologação real H3. A issue #70 não é encerrada.

## Validação

Nove testes novos em `TransacaoAutenticidadeTest` no módulo de regressão existente `tests/unit/test_atualizacao_integridade.py`, com matriz de recuperação, igualdade integral de registro, estados inconsistentes, bloqueio de pendência, sequência estrita e preservação do piso. São testes puros com identidades fictícias; não simulam durabilidade, processo concorrente, manipulação de ACL ou substituição física. A CI backup-ui já cobre o módulo em Windows/Linux Python 3.12. Revisão adicional no chat conforme decisão R1 e Code Review independente no HEAD final.
