# Migração para PostgreSQL

> **ATENÇÃO: PROCEDIMENTO LEGADO.** Este documento descreve a conexão
> PostgreSQL direta que já existe no código, destinada a testes de uma
> instalação tradicional. **Não é a arquitetura aprovada para o futuro
> Supabase multiempresa.** Não distribua `SEAGBH_DB_PASSWORD`, credenciais
> PostgreSQL privilegiadas ou `service_role` no aplicativo Windows. O script
> de migração aceita `--truncate`, que pode apagar dados do destino.
> Consulte `docs/arquitetura-multiativacao.md` antes de qualquer migração.
> SEG-03F.3a protege somente a origem; não libera a migração operacional.
> A política de destino, TRUNCATE, sequências e recuperação está pendente (F.3b).
>

Este projeto agora suporta dois bancos:
- `sqlite` (padrão atual)
- `postgres` (multiusuário)

## 1) Pré-requisitos

1. PostgreSQL instalado e em execução.
2. Banco criado (ex.: `seagbh`).
3. Dependência Python instalada:

```powershell
pip install "psycopg[binary]"
```

## 2) Configurar conexão

Edite [.env](.env) e preencha:

- `SEAGBH_DB_ENGINE=postgres`
- `SEAGBH_DB_HOST`
- `SEAGBH_DB_PORT`
- `SEAGBH_DB_NAME`
- `SEAGBH_DB_USER`
- `SEAGBH_DB_PASSWORD`

Observação: o sistema e os scripts em `tools/` carregam automaticamente o arquivo `.env`.

Teste a conexão antes da migração:

```powershell
python tools/testar_conexao_postgres.py
```

## 3) Migrar dados do SQLite

Exemplo histórico de comando, **não executar contra dados reais nesta etapa**.
O caminho SQLite é obrigatório e deve apontar para arquivo existente em volume
local confiável; caminhos relativos explícitos são interpretados a partir do
diretório atual, sem resolver links antes da validação da barreira.
A origem usa concessão compartilhada, mode=ro e snapshot único; isso não
impede clientes antigos/externos de ignorar a barreira. O app deve estar
fechado, e o destino e o uso de --truncate exigem autorização separada:

```powershell
python tools/migrar_sqlite_para_postgres.py --sqlite-path .\src\seaghb.db --truncate
```

O script:
- cria o schema no PostgreSQL se necessário;
- copia dados preservando IDs;
- ajusta sequências (`SERIAL`) conforme a lógica legada; a operação setval não é transacional e sua segurança ainda não foi comprovada.
- fecha a origem antes da confirmação normal da transação PostgreSQL; isso não garante rollback de todos os efeitos no destino.

## 4) Validar

1. Abra o sistema com `SEAGBH_DB_ENGINE=postgres`.
2. Confira telas principais: Equipamentos, Eventos, Manutenção e Relatórios.
3. Faça um teste de escrita (cadastro + consulta + retorno).

## 5) Rollback rápido

Se precisar voltar imediatamente:
- troque `SEAGBH_DB_ENGINE=sqlite` no `.env`;
- reinicie o sistema.
