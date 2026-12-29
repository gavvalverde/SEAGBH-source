# SEG-03F.4 | Matriz consolidada e encerramento técnico condicionado

Base examinada: `c5c3be004d1e54791a6c4f5b857c473845ab7523` (PR #134 integrado). Evidência remota consultada: run push 52532059146, jobs 162527767166 Windows e 162527767609 Ubuntu, Python 3.12. Ambos executaram 337 casos; Windows 333 ok/4 skips, Linux 332 ok/5 skips. Logs incluem teste negativo de leitura externa, snapshot de migração, recusa libpq implícita e commit ambíguo. São execuções da base, não resultados do presente PR. Não somar casos repetidos entre sistemas ou workflows. A matriz deste PR deve executar os seis novos métodos nos dois sistemas, além das regressões anteriores.

## Fronteiras e evidência esperada

| Fronteira | Evidência automatizada | Limite residual |
|---|---|---|
| Concessão cooperativa | test_barreira_sqlite: compartilhado/exclusivo, disputa real, prazo, crash, aliases, fork Linux, namespace Windows, descritor e close incerto | Não impede cliente antigo ou direto; não prova identidade física nem resistência a substituição externa |
| Controle negativo | Preservar leitura externa durante manutenção; novo subprocesso confirma escrita SQLite via mode=rw enquanto lock exclusivo cooperativo permanece ativo | Resultado positivo do teste demonstra LIMITAÇÃO, não exclusividade global; nunca substituir arquivo real com base na concessão |
| Sessão protegida | test_conexao_sqlite_protegida: ordem de aquisição, dono thread/processo, falhas de connect/cursor/close, rollback sem commit implícito | Sessão cooperativa, SQL confiável, fechamento pendente exige recuperação do dono |
| Snapshot RO | Novo teste: leitor protegido, escritor protegido em subprocesso, snapshot antigo consistente, manutenção recusada e checkpoint TRUNCATE ocupado até close; nova sessão enxerga commit | WAL pode crescer; não há limite de duração total ou memória; sem garantias contra clientes externos |
| Preparação RO | Novo teste injeta falha no authorizer e no close nativo, exige FechamentoPendente e confirma lock ocupado em subprocesso, retry pelo dono libera | Fault injection, não demonstra todos os erros de driver/OS |
| Aborto RO | Novo teste rollback encerra snapshot, tentativa de leitura recusada, concessão mantida até close | Não retomar leitura implicitamente |
| Inicialização e workers | test_database_sqlite_protegido e test_encerramento_gui: configuração fixa, ausência sem criação/fallback, DDL legado e rollback, workers RO, drenagem e atualização bloqueada | Entrada normal não ativada por padrão; piloto rw ainda executa DDL/migração; compatibilidade completa pendente |
| Backup, preflight, restauração | test_backup_sqlite/test_restauracao_sqlite/test_encerramento_gui: snapshot, semântica, retenção, falhas, destino preflight sem escrita, executor sintético | Preflight não é reserva contínua; executor lab não autoriza operação; compatibilidade/exclusividade global pendentes |
| Migração origem/destino | test_database_sqlite_protegido: snapshot e projeções, identidade lógica PG, schema novo, proibição TRUNCATE, sequência histórica, rollback, commit ambíguo; novos testes leitura/DDL/sequência tardias e interrupção durante commit + close falho | PG mockado; sem homologação TLS/identidade física, atomicidade, event triggers, default privileges, recuperação em servidor real |
| Integridade e esquema | test_integridade_estoque_m1, diagnóstico e bootstrap lab em test_database_sqlite_protegido | estrutura_reconhecida não significa compatibilidade_comprovada; bootstrap experimental não ligado ao startup |

## Execução e condições de aceite

Workflow existente sqlite-barreira-ci.yml: ubuntu-24.04/windows-2022, Python 3.12, venv sem pip, unittest -v, ResourceWarning como erro, timeout de suíte. Alterações nos três módulos já incluídos nos filtros disparam a matriz sem editar workflow. Conferir logs dos dois jobs e os seis novos nomes, conclusão dos checks aplicáveis, skips justificados e Codex do HEAD final. Após squash merge, repetir verificação push. A suíte local não foi executada pelo conector. Nenhuma mudança de código operacional, configuração, licenciamento, serviços, release, credenciais ou allowlist.

## Gates que permanecem fechados

F.4 consolida evidência de desenvolvimento e não altera os gates G1–G6 de F.2b.3. A conclusão técnica de SEG-03F depende da CI e revisão deste PR, não constitui autorização para piloto default, migração real, restauração, distribuição, uso multiempresa ou desativação do legado. Exigir inventário de instalações autorizadas e clientes antigos, compatibilidade completa e identidade, exclusividade real de manutenção, startup/rollback, persistência da configuração no restart, distribuição e aceite explícito. Filtros ainda não cobrem isoladamente alterações em esquema_sqlite/bootstrap_sqlite_lab/migrar_sqlite_para_postgres; SEG-01A e allowlist de distribuição permanecem pendentes conforme política anterior. Não mudar workflows sem autorização. Em etapa futura, validar PostgreSQL dedicado com dados sintéticos e testes de transação/colisão/recuperação reais somente após aprovação específica; não conectar Supabase operacional.

Referências: docs/sqlite-seg-03f1.md, docs/sqlite-seg-03f2b3.md, docs/sqlite-seg-03f3a.md, docs/sqlite-seg-03f3b.md. Registrar evidência final no PR; não declarar homologação operacional nem avançar automaticamente para G/H.
