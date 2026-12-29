# SEG-03A — Linha de base da integridade SQLite
## Escopo e evidência
Base examinada: [8984bb88002c15c24b08fae5edb2f539f6041468](https://github.com/gavvalverde/SEAGBH-source/commit/8984bb88002c15c24b08fae5edb2f539f6041468). SEG-02 experimental integrada; [CI pós-merge](https://github.com/gavvalverde/SEAGBH-source/actions/runs/52427372331) confirmada (140 casos por plataforma, 139 aprovados, 1 skip). Essa CI é de licenciamento, não prova integridade do banco operacional.
Auditoria estática direcionada do SQLite operacional, chamadores e fronteiras de manutenção; não é inventário exaustivo de processos implantados. Reutiliza [inventário anterior](inventario-conexoes-sqlite.md), [cobertura da barreira](auditoria-cobertura-barreira-sqlite.md) e [protocolo de manutenção](restauracao-sqlite-manutencao.md), mas distingue alterações posteriores. Foram lidos database.py, conexao_sqlite_protegida.py, backup_sqlite.py, restauracao_sqlite.py, executor_restauracao_sqlite.py, sync_outbox.py, pontos de chamada da GUI, ferramenta de migração PostgreSQL e testes de estoque/proteção. Sem leitura de banco operacional, .env, histórico, credencial ou execução da aplicação. Nenhuma mudança funcional; não habilita restauração, barreira obrigatória, release ou backend.
As âncoras abaixo referem-se ao código da base indicada. Severidade considera perda/inconsistência de dados e impacto operacional; não implica corrupção observada em instalação real. Classificação: C = confirmado por leitura; M = mecanismo demonstrado em fixture mínima, não teste do módulo; H = hipótese a reproduzir no código antes de corrigir.

## Controles existentes a preservar
| Controle | Evidência na base | Limite |
|---|---|---|
| Movimentações serializadas | database.py:465–486, 590–622, 769–793; BEGIN IMMEDIATE, rollback e conclusão do evento no mesmo commit | Não cobre todos os métodos de escrita nem clientes externos |
| Invariantes de estoque | database.py:508–565, 900–962; consulta conjunta, validação de saídas, retornos e manutenção | Não equivale a validação global de dados existentes |
| Sessão protegida | database.py:306–328; conexao_sqlite_protegida.py:123–182 | Piloto explícito; não é modo padrão |
| Migração protegida | database.py:448–462; test_database_sqlite_protegido.test_segundo_alter_falho_reverte_migracao_e_libera | Teste existente da rota protegida; não prova rota padrão |
| Backup consistente | backup_sqlite.py:367–444; SQLite backup API, staging e validação | Proteção cooperativa opcional; sem garantia de restauração |
| Validação do backup | backup_sqlite.py:178–233; integrity_check, foreign_key_check, colunas/PK, hash | Não valida toda a semântica de DDL e negócio |
| Restauração | restauracao_sqlite.py:433–486; executor_restauracao_sqlite.py:321–343; dialogs_utils.py:87–104 | Preflight consultivo, executor sintético, botão desativado |
| Outbox | sync_outbox.py:81–100,172; transação do chamador | Não integrada às escritas de negócio, sem ACK real |

## Achados priorizados
| ID | Severidade / classe | Causa e consequência | Critério de correção |
|---|---|---|---|
| S01 | Alta / C+M | database.py:446–462: BEGIN IMMEDIATE e relançamento de falha de ALTER só quando _sqlite_protegido. Rota padrão ignora Exception e confirma ao final. Primeiro ALTER pode persistir e o segundo falhar; startup pode continuar com esquema incompleto. | SQLite padrão e protegido: serializar inspeção/DDL, falha visível, rollback integral das alterações da migração, reabertura idempotente, dados/IDs preservados. Não alterar PostgreSQL silenciosamente. |
| S02 | Alta / C | database.py:332–432: CREATE TABLE IF NOT EXISTS em script e commit antes de _atualizar_estrutura. DDL existente com nome igual não é validado. A criação inicial e a atualização constituem fases separadas, não uma migração versionada atômica única. | Definir unidade de bootstrap/migração, esquema mínimo verificável e política de versões futuras/desconhecidas; não reconstruir tabelas ou descartar dados sem aprovação. |
| S03 | Alta / C, impacto H | database.py:711–719,836–841,995–1009,1134–1141: INSERT/UPDATE e commit sem tratamento local uniforme na rota legada. Falha pós-escrita ou no commit pode deixar transação pendente para chamada posterior. Rota protegida tem recuperação em _AcessoSQLiteProtegido; operações compostas já recuperam. | Injetar falhas antes/depois da escrita e no commit em cada método, conferir persistência por segunda conexão, rollback e bloqueio se rollback falhar; contrato de retorno mantido. |
| S04 | Alta / C | tab_equipamentos.py:192–202,266–273,311–312 e dialogs.py:177–196: operação e auditoria são commits separados. No cadastro de equipamento, falha da auditoria pode exibir falha após cadastro persistido; item_id=0 não identifica o registro criado. Criação de evento já apresenta aviso de sucesso parcial explícito. | Decidir trilha obrigatória versus informativa; se obrigatória, negócio + auditoria na mesma transação com ID real. Se informativa, UI distinguir sucesso do negócio e falha da trilha. Sem dupla auditoria. |
| S05 | Alta / C | main_qt.py:99–102 não passa caminho protegido; main_window.py:124–150 escolhe Database padrão, database.py:280–294 grava .lock por sobrescrita e abre sqlite3 diretamente. O arquivo não é lock exclusivo, e a barreira piloto não cobre entrada padrão. | Inventariar fábricas e workers, testar contenção, fechamento e migração de caminhos; homologação explícita antes de alterar modo padrão. |
| S06 | Alta / C+M | database.py:291–294 habilita FK sem verificar retorno na rota padrão; :403–420 define FK no DDL novo e tipo com CHECK mas sem NOT NULL. Habilitar FK não corrige órfãos históricos; CHECK permite NULL. CREATE IF NOT EXISTS não adiciona FK a tabela legada deficiente. | Diagnóstico consultivo de esquema, foreign_key_list/check, tipos, invariantes; não limpar órfãos nem reparar histórico automaticamente. |
| S07 | Alta / C+M | backup_sqlite.py:204–219 valida integridade, FKs declaradas, nomes de colunas e PK id; uma tabela sem FK declarada pode passar foreign_key_check mesmo com órfão lógico. Preflight já declara compatibilidade não comprovada. | Separar integridade física, estrutura, referência e negócio; fixtures com restrições ausentes e dados inválidos. Não autorizar restauração por hash ou integrity_check isolados. |
| S08 | Alta / C | tools/migrar_sqlite_para_postgres.py:181–222: abertura SQLite fora da barreira, leitura por tabela sem snapshot único explícito, conexões abertas antes do try/finally. Possível visão cruzada de commits concorrentes, vazamento de recurso em falha e risco da opção TRUNCATE no destino. | PR independente: fonte estável/RO, transação de leitura, cleanup progressivo, teste com PostgreSQL simulado e autorização separada para uso real. |
| S09 | Alta / C | Backup protegido opcional (backup_sqlite.py:384–388); manutenção real não demonstrada contra versões antigas, programas externos, WAL/SHM e diário pendente. | Manter restauração GUI bloqueada, provar adoção transversal e exclusividade operacional, resgate/quarentena/diário e recuperação após interrupção. |
| S10 | Média / C | sync_outbox.py exige transação mas não está ligada às escritas. Não há compromisso atômico negócio+evento de sincronização. | Não integrar sem identidade/tenant, política de conflitos e ACK autenticado; futura trilha, não requisito para corrigir SQLite local. |

## Controles mínimos executados fora do repositório
Python 3.13.5 / SQLite 3.46.1, diretório temporário descartado, stdlib apenas. Não houve execução do Database, do aplicativo, da suíte CI nem do PostgreSQL. Os controles confirmam mecanismos SQLite, não reproduzem a aplicação integralmente; alvo CI continua Python 3.12 Windows/Ubuntu.
1. Tabela eventos sintética com uma linha, ALTER local_evento sem BEGIN; segundo ALTER com NOT NULL sem default (falha OperationalError deliberada), commit: colunas id, nome_evento, local_evento. Migração parcial observada.
2. BEGIN IMMEDIATE; ALTER notas; rollback: notas ausente, esquema anterior preservado.
3. Tabela sintética movimentos sem FK declarada, evento_id inexistente e tipo NULL com CHECK(tipo IN ('saida','retorno')). integrity_check=[('ok',)], foreign_key_check=[], tipo NULL persistido. Controle negativo confirma que verificações não inferem restrições ausentes.
Reproduzir os defeitos do projeto com Database redirecionado a fixture, comparação por conexão externa e falhas injetadas, antes de considerar correções aprovadas. A matriz existente .github/workflows/sqlite-barreira-ci.yml executa seis módulos em venv sem pip, Windows/Ubuntu 3.12, incluindo teste de migração protegida, concorrência de estoque, backup, restauração e sessão. Não houve reexecução dessa matriz para esta auditoria documental.

## Sequência proposta (uma alteração por PR)
| Incremento | Objetivo | Aceite |
|---|---|---|
| SEG-03A | Linha de base e rastreabilidade | Documento revisado; nenhum efeito operacional |
| SEG-03B.1 | Atomicidade da atualização de esquema SQLite (S01) | Regressões do padrão e protegido, segundo ALTER falho, concorrência, reabertura, IDs/dados preservados; manter comportamento PostgreSQL explicitamente fora da alteração |
| SEG-03B.2 | Contrato de esquema e bootstrap (S02/S06) | Diagnóstico versionado e não destrutivo; distinguir novo, legado, incompatível; decidir política de falha antes de reconstruir tabelas |
| SEG-03C | Escritas e recuperação (S03) | Falhas de commit/rollback, nenhuma escrita residual confirmada pela próxima operação |
| SEG-03D | Auditoria e unidades de negócio (S04) | Decisão humana sobre atomicidade de negócio+trilha, IDs e comportamento da UI; preservar M1 |
| SEG-03E | Backup/validação semântica (S07) | Artefatos estáveis, restrições e invariantes, sem autorização de restauração |
| SEG-03F | Cobertura de conexões e ferramentas (S05/S08) | Fábricas e workers, snapshot de migração, contenção e cleanup, compatibilidade PostgreSQL |
| SEG-03G | Manutenção e recuperação (S09) | Homologação sintética adversarial e critérios de operação; aprovação específica para qualquer restauração real |
| SEG-03H | Auditoria de encerramento | Evidências por SHA, riscos residuais e limites; S10 mantido em trilha de sincronização |

Priorização proposta: B.1 antes de ativar a barreira padrão ou mudar política de exclusão/auditoria. Corrigir migração parcial sem misturar mudanças de esquema irreversíveis, PostgreSQL, sincronização, licenciamento ou distribuição. A SEG-02 permanece experimental com NO-GO operacional. O roadmap é proposta de trabalho, não autorização de produção nem métrica percentual de segurança.
