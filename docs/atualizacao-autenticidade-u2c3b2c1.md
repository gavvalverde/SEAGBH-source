# K70-U2C3B2C1 — Diagnóstico de recuperação do diário

Base `c435b68d70ac4b812eed5098d0fadc8b93f81507`. Continua [B2B](atualizacao-autenticidade-u2c3b2b.md). PR #153: CI 52766436933 com 248 aprovados Windows (2 skips), 231 Linux (19 skips), cinco ensaios nativos aprovados; pós-merge 52767693507 e 52767693699 aprovados.

## Decisão

O SQLite pode executar rollback de hot journal antes de devolver uma leitura; abrir um original com resíduo para conferir o marco pode modificá-lo antes de decidir se o resultado é aceitável. Preservar o par banco+journal e não apagar o journal para desbloquear. Não ativar recuperação real, não substituir o original por uma cópia recuperada (file ID mudaria), não aceitar história local antiga nem atualizar automaticamente a inscrição. B2B permanece fail-closed para qualquer auxiliar residual.

Esta parcela é experimental: modelo puro de diagnóstico e ensaio de crash/rollback de uma fixture criada pelo teste. A captura de um par operacional estável, sua proveniência, proteção de cópias, validação do journal (inclusive super-journal/ATTACH), isolamento de dados não confiáveis e recuperação efetiva ainda são etapas distintas. Não oferecer API que abra/copie journals arbitrários. Nenhuma alteração de VFS, schema, PRAGMAs operacionais ou chamadores.

## Contrato

`avaliar_recuperacao` recebe inscrição esperada, identidade de armazenamento previamente cadastrada e duas observações da identidade original, duas observações da âncora externa antes/depois do ensaio e marco do histórico integral recuperado em cópia. Dados inválidos levantam ValueError; ausência ou divergência de identidade/inscrição bloqueia, âncora indisponível ou alterada bloqueia (mesmo que o resultado coincida com a segunda observação), falta de marco bloqueia. Quando ambos os vínculos e observações coincidem, reutiliza comparar_ancora da U2C3A: revisão menor/maior, mesmo número com piso/digest divergente ou escopo/caminho divergente nunca são coincidência. Apenas igualdade integral produz COINCIDENTE.

COINCIDENTE é diagnóstico, não autorização para recuperar ou instalar. Este modelo não autentica, não verifica frescor, não demonstra proveniência das observações, não detecta mudança seguida de retorno à mesma observação, não comprova captura estável ou vínculo físico da cópia. O vínculo esperado entre inscrição e identidade deve vir de autoridade independente. A futura coordenação U2C3C deve manter exclusão/fencing/intenções durante todo o ciclo; não há provedor real nem avanço automático de âncora. Uma transação física pendente continua pendente. Cenários com intenção externa em aberto exigem reconciliação específica; este modelo não resolve tais intenções.

## Ensaios

Sete novos testes portáveis: igualdade/ausência de marco, identidade ausente/alterada antes ou depois, âncora indisponível/inscrição divergente, mudança de âncora durante ensaio, revisões/piso/digest/caminho divergentes, tipos inválidos e crash real em processo filho. Fixture com 64 ciclos de preparar/encerrar por rollback e uma preparação pendente (piso 72); uma transação SQLite de teste atualiza várias páginas sem commit, força cache spill e termina via os._exit(42). Exige bytes do banco modificados, journal com cabeçalho válido e tamanho maior que 512, copia o par para outra pasta temporária e usa a recuperação SQLite normal somente na cópia. Compara estado, marco e piso completos, preserva pendência, verifica remoção do journal na cópia e bytes inalterados do par original. Âncora simulada coincidente versus adiantada. Não simula falha de energia, segunda identidade, recuperação NTFS protegida nem dados do produto. Não presume que qualquer journal seja recuperável.

Linux CPython 3.13.5: 66 testes coletados nos módulos extraídos (7 novos), 50 aprovados e 16 skips exclusivos do Windows; suíte integral e compatibilidade do ensaio de crash em Windows 3.12 aguardam CI. Nenhum novo workflow, dependência, Firebase, política de segurança, banco de negócio, serviço externo ou executável alterado. Code Review convencional e auditoria complementar no HEAD final antes do merge. Provisionamento, captura/recuperação operacional, cache TUF, snapshots, coordenação independente e H3 continuam gates.

Referências: [SQLite Locking and Concurrency](https://www.sqlite.org/lockingv3.html), [Atomic Commit](https://www.sqlite.org/atomiccommit.html), [How To Corrupt An SQLite Database File](https://www.sqlite.org/howtocorrupt.html).
