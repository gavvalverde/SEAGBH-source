# SEG-03D.1 | Auditoria transacional SQLite opt-in
Base: `0621ef8fed557c5c7370205ddba9992cd79eae72`. CI pós-merge #121: três workflows aprovados; SQLite 280 casos em cada plataforma (Windows 276/4 skips, Ubuntu 275/5 skips).
## Inventário S04 e proposta pendente de política
- tab_equipamentos.py:192–194 cadastro com item_id=0; 266–278 edição com aviso de auditoria parcial; 311–316 exclusão antes de auditoria e mensagem genérica de falha.
- dialogs.py:177–196 criação de evento e saídas confirmadas antes da auditoria, aviso parcial.
- Proposta: os quatro registros já emitidos pela UI passam a ser obrigatórios na rota SQLite; falha de auditoria anterior ao commit reverte negócio e registro. Não ampliar automaticamente a outras ações. PostgreSQL permanece legado. Identidade/autor, retenção, inviolabilidade e cobertura de outras ações exigem política própria.
## Capacidade opt-in
Quatro métodos Database aceitam apenas por palavra-chave auditar=True, sem mudar chamadas existentes. Usa BEGIN IMMEDIATE e commit único com _inserir_auditoria interno sem commit; registra ID real e mantém detalhes/ações atuais. Cadastro opt-in retorna ID; edição de alvo inexistente recusa; exclusão mantém a política de exclusão vigente. Criação inclui movimentações de saída. PostgreSQL opt-in recusa antes de SQL; chamadas padrão preservadas. Não chamar registrar_auditoria novamente após operação opt-in.
## Testes
Cinco métodos matriciais: quatro operações x duas rotas SQLite x sucesso/falha antes do INSERT de auditoria/falha após INSERT/KeyboardInterrupt/falha antes do commit. Verificam snapshot de negócio, auditoria e sqlite_sequence, retry, commit único, ID real, exclusão com histórico, saídas, reabertura. Mais recusa de alvo inexistente/duplicado e mock PostgreSQL. CI oficial ainda pendente.
## Limites e próximo gate
Sem mudança de UI, DDL, workflows, PostgreSQL real ou banco operacional; comportamento padrão permanece. D.2 depende de aprovação explícita da política e adoção pelos quatro handlers, testes Qt de mensagem e ausência de duplicidade, separação de falhas de refresh pós-commit. Não resolve commit ambíguo, autoria autenticada, auditoria adulterada, acesso direto externo ou garantia de durabilidade física.
