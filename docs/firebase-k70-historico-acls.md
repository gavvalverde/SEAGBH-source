# K70.3 | Histórico privado e ACLs

Base de auditoria: `a6f00a7b2cf272cd880b294574a32c7ff8baadfb`. Escopo: código e fixtures sintéticas; nenhuma leitura de histórico real, mudança de ACL operacional ou ativação.

## Fronteira de confiança

O armazenamento privado opt-in usa SQLite em claro no perfil do operador. A sessão Firebase autorizada é necessária na janela, mas não é uma fronteira contra outro processo com a mesma identidade do SO. SYSTEM, administradores e root estão dentro da fronteira privilegiada. O ponto de entrada normal ainda usa o legado; o bloqueio de novos históricos no Git não remove cópias anteriores. Não declarar K70.3 operacionalmente concluída com base apenas na CI.

## Evidências automatizadas

As regressões existentes cobrem importação, recuperação, concorrência, permissões, hardlinks e, no Linux, symlinks e volumes remotos. Acrescentam-se casos de journal inseguro nos dois bancos, WAL/SHM inesperado e ancestral com direito de remoção por terceiros. Os testes exigem recusa antes de abrir SQLite, preservação do conteúdo sintético e recuperação após retirar a condição insegura. Executar a CI Firebase Auth Offline Regression nos dois sistemas, conferir logs no HEAD e no squash. Não equivalem a teste de acesso efetivo por segunda identidade.

## Aceite operacional separado

Em máquina de homologação representativa e sem dados reais, operador autorizado deve:

1. Identificar conta do SO dedicada, versão do Windows, volume NTFS local e diretórios de destino e backup. Não compartilhar a conta do operador.
2. Criar somente fixtures e importar no destino privado pela integração controlada. Conferir dono, DACL protegida, herança e ACL efetiva de diretórios, bancos, journals e cópias. No Linux conferir 0700/0600, dono e ancestrais.
3. Com outra conta padrão não administrativa, tentar listar, ler, copiar, modificar, excluir e substituir os arquivos/diretório sintéticos; exigir recusa, inclusive sem iniciar a GUI. Confirmar que login Firebase comum não abre a janela. Não elevar a segunda conta.
4. Confirmar leitura e escrita pelo operador, movimentação, restauração de snapshot sintético e recuperação após falha. Verificar destinos de exportação e backups: não presumir que a ACL do SQLite protege arquivos exportados.
5. Registrar somente versão, classe de identidade, operação e resultado permitido/negado, sem nomes, SIDs, caminhos pessoais ou conteúdos. Se algum acesso indevido for possível, suspender a ativação.

A migração real, tratamento de cópias históricas públicas e revogação de material exposto exigem decisão e janela específicas. Não remover JSONs rastreados nem alterar o histórico Git nesta etapa. K70.4 e o aceite final permanecem pendentes.
