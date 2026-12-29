# Migração para PostgreSQL (legado, homologação)

**Não executar contra bancos reais.** O caminho PostgreSQL direto não é a arquitetura Supabase multiempresa (ver docs/arquitetura-multiativacao.md). F.3a protege a origem; F.3b restringe a carga ao schema novo e isolado em ambiente autorizado de homologação. Nenhum teste real de PostgreSQL ou aceite operacional foi realizado.

Os manuais históricos docs/manual_implantacao_postgresql_v2.txt e .pdf descrevem a CLI antiga e não são instruções de implantação válidas para este contrato. Não executar seus comandos de migração.

O comando histórico com --truncate foi aposentado: a opção é recusada, sem conexão. Não existe modo de sobrescrever, anexar ou reutilizar tabelas existentes. O aplicativo PostgreSQL legado permanece inalterado e não seleciona automaticamente o schema criado.

## Contrato de homologação futura

- SQLite existente, caminho explícito, diretório local confiável; concessão cooperativa e snapshot somente leitura. Fechar clientes antigos e controlar escritores externos.
- Servidor PostgreSQL dedicado, confiável, explicitamente autorizado, sem dados reais, sem event triggers ou extensões não avaliados e com role de teste não privilegiada, autorizada a criar apenas o schema previsto. Não usar Supabase ou conta administrativa.
- TLS verify-full, CA confiável instalada/configurada pelo operador, credencial de teste entregue ao processo na variável SEAGBH_DB_PASSWORD (não colocar em argumentos, logs ou arquivos versionados). O script não carrega .env nem usa valores padrão de host, usuário, porta ou banco. Ambiente libpq confiável, sem redirecionamentos por serviço/hostaddr. Conferir endpoint, certificado, banco e role contra o plano.
- Schema novo equipalvo_migracao_<identificador>, não public. CREATE SCHEMA sem IF NOT EXISTS. DDL e carga qualificadas, uma transação, reinício transacional das sequências preservando a marca AUTOINCREMENT da origem. IDs positivos de faixa SERIAL, com espaço para pelo menos um próximo ID. Se a origem não oferecer sqlite_sequence ou projeções esperadas, recusar. Não é validação integral do esquema ou dos dados.

A CLI exige --sqlite-path, --pg-host, --pg-port, --pg-db, --pg-user, --pg-schema e --confirmar-homologacao. A confirmação expressa intenção do operador, não é mecanismo de autorização independente. O uso real depende de procedimento homologado e autorização específica.

## Falha e recuperação

Falha antes de commit tenta rollback. Falha do rollback é estado não confirmado. Falha durante commit é indeterminada: a transação pode ter sido confirmada antes de perder a resposta. Não repetir automaticamente, não apagar schema, não inferir rollback. Encerrar recursos, verificar destino por conexão independente autorizada e reconciliar o resultado com a origem preservada. Schema existente impede nova carga. Falha de fechamento após commit confirmado é distinta de falha de commit.

Trocar SEAGBH_DB_ENGINE não desfaz dados copiados ou alterações posteriores. Nenhuma reversão automática ou migração de produção está autorizada. Ver docs/sqlite-seg-03f3a.md e docs/sqlite-seg-03f3b.md.
