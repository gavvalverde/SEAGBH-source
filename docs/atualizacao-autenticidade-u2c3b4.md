# K70-U2C3B4 — Custódia experimental de evidências

Base `b00cb5425889b99764aacc1cc8f1771675a5ccaa`, PR #158 integrado; pós-merge 52803075109, 52803074586 e 52803074622 aprovados. Continua C2/C3/C4 e B3 sem alterar inventário H2A.

## Contrato

`custodiar(pasta, inscricao=..., identidade_esperada=..., escopo=..., caminho=...)` mantém a cadeia e a trava existente durante captura, validação estrutural, gravação e releitura. Reutiliza captura C2 (handles exclusivos dos originais durante leitura) e vinculação C4. Após a captura, os handles dos originais são fechados, mas a trava permanece; não se afirma imutabilidade contra escritores que não cooperem ou contra SID autorizado. A captura inválida não gera pacote.

Um único arquivo `evidencia-<digest C4>.bin` na área privada da origem, sem caminho de destino arbitrário. Formato v1: big-endian >8sQII, magic EQCAP001, ID do journal, comprimento do banco, comprimento do journal; bytes exatos do banco e journal, sem metadados de contexto autoautenticados. Limite 16 MiB por componente, 32 MiB + 24 bytes no pacote. A criação usa CREATE_NEW, share zero, GENERIC_READ/WRITE apenas nessa modalidade; valida objeto vazio, volume, nome GUID, ID, ACL, links, sem reparse. WriteFile em blocos, exige contagem integral, FlushFileBuffers, SetFilePointerEx para releitura no mesmo handle, comparação integral e novo digest C4. Recibo imutável contém digest e file ID, devolvido apenas após fechamento bem-sucedido de todos os contextos. Não se afirma atomicidade ou durabilidade de entrada de diretório frente a falta de energia.

`ler_custodia(..., recibo=...)` exige referência previamente conservada por autoridade confiável fora do armazenamento local; revalida cadeia, nome, ACL, volume, ID antes e depois da leitura limitada, formato exato e digest rederivado com inscrição, identidade original, escopo e caminho externos. Não abre banco/journal originais ou SQLite. A existência de um pacote ou seu nome não constitui recibo. Não descobrir/inscrever automaticamente recibos, não reutilizar/renomear/apagar resíduos, não repetir escrita parcial. Mesmo digest em nome existente é erro. Não há limpeza automática, quota agregada, criptografia em repouso, proteção contra SID/admin/SYSTEM comprometido, rollback de volume, reutilização de IDs ou adulteração coordenada da referência externa. Não é backup independente; permanece no mesmo diretório/volume. Retenção, autoridade externa, executor isolado, recuperação e uso operacional continuam fora deste contrato.

## Ensaios

Harness isolado Linux CPython 3.13.5: módulo novo real, C2/C3/C4 reais, auxiliares mínimos e backend simulado. Cinco testes passaram; dois ensaios nativos coletados e pulados. CI existente deve confirmar Windows/NTFS, captura real de fixture sintética, WriteFile/flush/releitura, recusa de duplicata, adulteração, hardlink e troca de identidade. A fixture nativa retém diretório privado e trava, não comprova cadeia completa de ancestrais do host ou recuperação SQLite real. Nenhuma alteração a workflow, dependências, helper ACL inventariado, Firebase, instalador ou produção.

## Escopo da issue #70

O aceite original refere-se à segurança administrativa Firebase, regras RTDB efetivamente implantadas, emulador, compatibilidade de clientes/históricos e plano de rollout/rollback. O desenvolvimento K70-U2 é uma frente de evolução distinta e não substitui evidência remota. Não ampliar automaticamente o aceite original a cada novo mecanismo; manter pendências reais explícitas e planejar as próximas entregas por capacidade funcional.
