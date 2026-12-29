# SEG-03F.2b.3 | Política de ativação operacional SQLite protegido

Base: `e2e986d05bb21d6602bf6f0e45b4ebaa613247a6` (PR #131, CI PR 5/5, Codex sem achados; pós-merge 52527266120, 52527266161 e 52527266134 aprovados).
Estado: **ativação operacional NÃO autorizada**. Este incremento registra a política e seus gates; não é implementação de um seletor operacional, liberação de distribuição, restauração ou migração real.

## 1. Decisão de arquitetura

A seleção de modo e identidade deve ocorrer uma única vez, antes de qualquer abertura do banco de estoque, sob configuração de implantação confiável e explícita. Licenciamento continua obrigatório antes da abertura operacional; não é autorização de criação, migração, restauração ou manutenção. Não aceitar seleção por conteúdo do próprio banco, descoberta automática de arquivo, ausência de arquivo, argumento ambíguo ou erro de abertura. Não converter falha de proteção em fallback legado. A configuração imutável da sessão vincula principal, consultas e backup à identidade lógica; não constitui prova de identidade física.

| Modo | Estado nesta base | Regra para implantação futura |
| --- | --- | --- |
| SQLite padrão legado | Inalterado, não cooperativo | Não anunciar manutenção exclusiva; nunca fallback implícito do protegido. |
| Piloto de criação programática | Homologação anterior, permite criar | Somente fixture descartável; não reutilizar como autorização operacional. |
| Piloto de existente programático | Principal rw; dashboard/atrasos ro; backup protegido | Somente homologação controlada; sem flag pública, atualização automática ou promoção a default. |
| SQLite protegido operacional existente | Não disponível | Requer autorização de implantação vinculada a escopo, versão e alvo, gates abaixo e abertura existente sem criação ou migração implícita. |
| Criação/migração de esquema | Lab e legado, não política operacional | Operação separada, consentimento explícito, manutenção exclusiva, resgate e transação validada. |
| PostgreSQL direto | Inalterado | Frente própria; não inferir compatibilidade nem autorizar migração. |

## 2. Gate de compatibilidade e inicialização

O diagnóstico B.2a é consultivo: compatibilidade_comprovada permanece falso mesmo em estrutura_reconhecida. B.2b é laboratório, aceita assinaturas literais delimitadas e user_version experimental 1. Não chamar o bootstrap lab no startup, não importar seu versionamento como política de produção, não normalizar DDL de origem desconhecida. A conexão principal do piloto existente ainda executa _criar_tabelas e _atualizar_estrutura após abrir rw. Isso pode mudar um banco vazio/legado; portanto o piloto NÃO é preflight e não deve abrir arquivos operacionais ainda.

| Resultado observado | Política futura de admissão |
| --- | --- |
| Ausente, vazio ou identidade não confirmada | Recusar abertura operacional; nunca criar implicitamente. |
| legado_migravel | Recusar uso operacional até migração separada, autorizada e validada. |
| estrutura_reconhecida | Candidato a validação adicional; não suficiente para admissão. |
| incompativel, nao_comprovado, corrupção, timeout ou erro | Recusar; diagnóstico mínimo sem valores privados; não reparar automaticamente. |

A futura rota de existente precisa comprovar a variante admitida e suas restrições (CHECK, DEFAULT, AUTOINCREMENT, índices/collations, triggers/objetos extras, tipos armazenados e invariantes de negócio relevantes), integridade física/referencial, versão e capacidade de abrir sob configuração segura. Usar diagnóstico limitado por orçamento de tempo/trabalho e snapshot; falha ou cancelamento não vira sucesso. Nenhuma escrita de DDL, versão ou journal antes do gate de compatibilidade. A transição de diagnóstico para uso exige controlar escritores cooperativos, identidade do arquivo, estabilidade do esquema e revalidar antes de aceitar; uma inspeção RO separada seguida de nova abertura não prova ausência de TOCTOU. Definir e testar como transferir concessão exclusiva/compartilhada sem janela insegura; não inventar promoção/downgrade que a barreira atual não oferece. Proibir ativação se não houver mecanismo de coordenação compatível com SQLite e plataforma. Uma concessão cooperativa não impede substituição por agentes externos; diretórios e ancestrais confiáveis, permissões e exclusão de versões antigas são requisitos de implantação.

## 3. Criação e migração autorizadas

Separar abertura existente (rw sem criação), criação de novo banco e migração de banco legado. Criação exige alvo explicitamente novo em raiz autorizada, reserva exclusiva e mecanismo de criação sem sobrescrever/adotar arquivo concorrente; verificar propriedade e limpar apenas artefatos comprovadamente desta tentativa. Não usar existência prévia como prova de criação exclusiva. Migração exige backup/resgate validado e estável, versão de origem e destino aprovadas, exclusão cooperativa e inventário de clientes externos, transação única de esquema/versão (sem executescript com commit implícito), verificação pós-transação e política para commit ambíguo. Rollback de código não equivale a rollback de dados. Nenhuma restauração operacional está autorizada por este documento.

## 4. Reinício, distribuição e retorno seguro

A entrada main programática não sobrevive ao reinício atual; o piloto existente bloqueia consulta/download de atualização na GUI. Manter bloqueio até especificar e testar persistência confiável da seleção e vínculo com versão/alvo aprovado, sem dados privados em argumentos/logs, preservando instalador e validação de licença. Testar reinício normal, --updated, falha de configuração, versão antiga e encerramento pendente. Não permitir downgrade para cliente não cooperativo enquanto houver manutenção ou migração incompatível. Rollback exige interromper novos trabalhos, encerrar conexões na thread dona e validar a política de dados antes de executar versão anterior. Não remover lock/sidecars manualmente como suposta prova de inatividade.

SEG-01A continua bloqueada: plano/liberação independentes, inventário de runtime, allowlist (lacuna de core/esquema_sqlite.py documentada em E.2c/F.1), hashes e homologação do pacote Windows. CI verde não autoriza build, release, Firebase ou distribuição. K70-U1 não prova funcionamento da aplicação completa. Não modificar workflows, allowlist, instalador ou serviços nesta etapa.

## 5. Gates verificáveis (todos necessários, não satisfeitos globalmente)

| Gate | Evidência exigida antes de promoção operacional |
| --- | --- |
| G1 Inventário autorizado | Variantes/versões reais, caminhos/volumes, ACL, WAL/SHM, espaço, clientes antigos/externos e carga. Somente dados minimizados, preferir cópias autorizadas; não publicar caminhos, IDs, SQL ou registros privados. |
| G2 Compatibilidade | Política de variantes admitidas versionada, fixtures representativas, recusa de desconhecidos, corrupção e timeout; nenhuma mutação em recusa. |
| G3 Identidade e exclusividade | Testes de processos, concorrência, remoção/troca de arquivo, links/reparse points, falhas de aquisição e fechamento; controle negativo de cliente não cooperativo preservado. |
| G4 Inicialização | Separação existente/criação/migração; falhas injetadas e recuperação, ausência de fallback e DDL não autorizado; validar licença antes de abrir, workers RO e backup de mesma identidade. |
| G5 Implantação/reinício | Seleção persistida e confiável, compatibilidade de atualização e downgrade, drenagem, rollback de implantação e recuperação demonstrados em homologação Windows. |
| G6 Distribuição e aceite | SEG-01A e artefato exato aprovados separadamente; decisão explícita de ativação para instalação/versão/alvo, nunca inferida de merge ou CI. |

A falta de inventário real, de autoridade de implantação e de teste do pacote congelado é impeditiva. Esses gates não são dispensados pela autorização de squash merge de PRs aprovados.

## 6. Sequência de trabalho

F.2b.3 registra a política conservadora; implementação da admissão operacional permanece condicionada a G1/G2/G3 e desenho de transição seguro. F.3a pode avançar independentemente em fixtures: fonte existente RO estável/cooperativa, snapshot único por migração e cleanup progressivo, sem PostgreSQL real, sem mudança da política destrutiva do destino. F.3b separa contrato de destino/commit/TRUNCATE/sequências; F.4 consolida matriz de falhas/concorrência e controles negativos. Não transformar aprovação de uma etapa em liberação operacional.

Verificação deste incremento: revisão documental contra F.1, F.2a, F.2b.1/2, B.1/B.2a/B.2b, E.2c, SEG-01A, K70-U1 e main_qt.py. Nenhuma mudança executável ou novo teste funcional; CI aplicável a documentação deve ser verificada no HEAD. Sem checkout ou suíte local completa, banco real, serviços, credenciais, release ou mudanças de configuração.
