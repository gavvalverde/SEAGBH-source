# SEG-03G.1 | Fronteiras de interrupção e recuperação sintética

Base: `7aec8f51aaa4c9e210cbb0d81bac1b5c03356667` (PR #135). SEG-03F encerrada tecnicamente: push 52534796696, Windows 339/343 ok (4 skips), Linux 338/343 ok (5 skips); seis novos casos aprovados nos dois jobs. Histórico 52534796646 aprovado. Conforme auditoria SEG-03A, SEG-03G trata de S09: manutenção e recuperação adversarial, sem autorização de restauração real.

## Plano incremental
- G.1: ampliar evidência de interrupção do executor sintético, antes/depois do diário e após finalização. Preservar testes existentes de troca, sidecars, resgate adulterado e terceiro estado.
- G.2: analisar e tratar estabilidade do candidato frente à retenção, reserva/cópia privada e identidade; separar diagnóstico de autorização, sem abrir destino operacional no preflight.
- G.3: contrato de manutenção e recuperação (entrada independente, autorização explícita, exclusividade real, diário pendente, retomada, resgate e registro de conclusão); decidir quais lacunas são implementáveis em laboratório e quais bloqueiam adoção. Não integrar executor de teste à GUI.
- H: auditoria de encerramento conforme roadmap original, sem liberar produção. Nomes G.1–G.3 são subdivisão proposta, não gates operacionais G1–G6 da F.2b.3.

## Matriz de interrupção
Os novos testes usam diretório temporário marcado, bancos sintéticos, subprocesso e os._exit(87) em fronteiras determinadas, sem sleeps. Comparam hashes antes/depois das tentativas de recuperar/restaurar, exigem origem e resgate preservados. Não simulam perda de energia, falha física de armazenamento ou corrupção do filesystem.

| Fronteira | Estado esperado | Conduta |
|---|---|---|
| Após resgate validado, antes de preparar substituto | Destino original, resgate existente, sem diário | Recuperação recusa sem_diario; nova restauração recusa resgate_ja_existe |
| Após cópia validada do substituto, antes da intenção | Destino original, substituto e resgate, sem diário | Intervenção manual, nenhuma exclusão ou promoção |
| Antes de publicar diário, após gravar preparo | Destino original, substituto e resgate, preparo presente | Intervenção manual; não interpretar intenção não publicada como autorização |
| Antes/depois da troca com diário publicado (testes anteriores) | Original ou novo | Reconciliação sob nova concessão; não repor bytes no destino |
| Após finalizar e remover diário, antes de retornar | Destino novo, resgate original, sem diário | Recuperação recusa sem_diario; sem confirmação ao chamador, não inferir sucesso nem repetir |

O último cenário demonstra lacuna de observabilidade, não perda observada de dados: a API não possui recibo durável independente da intenção. O primeiro demonstra que resgate existente isolado não constitui intenção de troca. Não inventar conclusão com base em ausência de diário. Uma eventual política de recibo, identificador de operação, idempotência e bloqueio de abertura diante de operação pendente precisa de contrato separado; o startup atual não consulta diário do executor sintético. Nenhum destes testes autoriza recuperar ou apagar artefatos de instalações reais.

## Aceite e limites
Quatro métodos novos no módulo test_restauracao_sqlite, já incluído na matriz Windows/Linux Python 3.12; confirmar nominalmente nos logs do HEAD e pós-merge. Sem suíte local executada pelo conector. Nenhum código operacional, executor, workflow, configuração, serviço, credencial, distribuição ou dados reais alterados. A barreira é cooperativa (controle negativo F.4), preflight não comprova exclusividade/compatibilidade ou estabilidade contínua, e marca de laboratório não autentica operadores. G.2/G.3 devem preservar NO-GO operacional e gates F.2b.3. CI verde não equivale a homologação de restauração, nem a teste de durabilidade sob queda de energia.
