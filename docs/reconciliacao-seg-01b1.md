# SEG-01B.1 · Reconciliação administrativa offline

O laboratório compara quatro fontes sintéticas explícitas e grava somente resultados derivados num SQLite privado separado. O histórico permanece sob `HistoricoLicencas`. O comando usa fixtures embutidas em diretórios temporários e devolve apenas estados, motivos e contagens.

```text
python -B -S -W error::ResourceWarning -m tools.reconciliacao
python -B -S -W error::ResourceWarning -m unittest -v tests.unit.test_reconciliacao_laboratorio tests.unit.test_historico_licencas
```

## Fronteira das fontes

| Entrada | Campos e papel |
|---|---|
| Ativos e excluídos, em JSON separado | ID, identidade de laboratório, plano, emissão, vencimento, material de ativação fictício e estado. O importador existente valida as origens, guarda seus bytes e exige unicidade entre os grupos. Duplicata nessas entradas devolve o código `duplicado` antes de importar qualquer grupo. |
| Snapshot remoto simulado | Revisão, instante UTC de observação, registros por ID com identidade, plano, vencimento, instalação e estado. A marca de autenticação vem do adaptador de laboratório em memória. Os registros remotos só fornecem fatos. |
| Confirmações simuladas | Decisão de aprovar ou reter, ID exato, revisão do lote e SHA-256 da evidência do caso. A prévia interna vincula o caso ao conjunto completo das fontes, à revisão e ao instante de avaliação. Durante a gravação, a evidência é reconstruída a partir dos dois grupos estáveis. |
| Contexto do laboratório | Revisão crescente do lote e instante UTC de avaliação explícito. O perfil de exemplo aceita observações autenticadas com idade inferior a 24 horas. Trata o vencimento como limite exclusivo por dia UTC. São parâmetros de laboratório para exercitar as fronteiras. |

O material de ativação fictício entra no digest para detectar alterações de origem. Seu conteúdo não serve como prova de titularidade. A marca de autenticação e os objetos de confirmação são simulados, sem chaves, assinatura real, autorização remota ou identidade verificável de operador. A CLI não procura arquivos no perfil do usuário nem aceita caminhos de entrada. A API de laboratório exige IDs e valores sintéticos e um histórico privado explicitamente injetado.

## Decisão

A ordem é deliberada. Uma negativa conhecida prevalece sobre uma aprovação, uma duplicata ou um conflito do mesmo caso.

| Precedência | Resultado |
|---|---|
| Revogação conhecida, local, do snapshot autenticado ou já persistida | `revogado`, inclusive na ausência de uma resposta posterior. |
| Exclusão no histórico administrativo, no snapshot autenticado ou já persistida | `excluido`, mesmo com nó remoto ativo e confirmação simulada positiva. |
| Mais de um registro ou decisão para o mesmo ID dentro de uma mesma fonte aceita | `duplicado`. Dois votos iguais também são multiplicidade. |
| Origem ausente, dados incompletos, snapshot fora da janela, vencimento ou emissão futura | `dados_insuficientes`. |
| Fatos utilizáveis com identidade, plano ou vencimento divergente | `conflito`. A aprovação simulada não escolhe qual fonte prevalece. |
| Fatos compatíveis sem decisão exata, decisão antiga ou retenção administrativa | `pendente`, com motivo específico. |
| Fatos compatíveis e vigentes, instalação presente e confirmação simulada exata | `elegivel` no lote sintético. |

Revogações e exclusões persistidas funcionam como bloqueios. Um snapshot antigo autenticado pode preservar uma negativa já conhecida, mas nunca produzir elegibilidade sem frescor. Revisão remota abaixo do maior valor autenticado observado, ou mesma revisão com conteúdo divergente, recusa o lote inteiro. Reativação, substituição de registro aceito e resolução de conflitos exigem desenho explícito posterior. O laboratório não reassina nem modifica registros de origem.

## Persistência, concorrência e recuperação

- A abertura do snapshot usa `BEGIN IMMEDIATE` no histórico privado. Lê ativos e excluídos no mesmo estado e mantém essa fronteira até a derivação confirmar. A ordem é histórico antes da base derivada. A CLI trabalha com diretórios privados distintos. Os bytes preservados pelo importador permanecem intactos.
- A base derivada usa o mesmo controle de caminhos, permissões e volume do histórico, journal de rollback, `synchronous=EXTRA`, esquema identificado e chaves estrangeiras. Lote, casos e bloqueios confirmam juntos. O banco armazena revisões, digests, IDs sintéticos e códigos. Seu conteúdo interno não é um relatório público.
- Repetir a última revisão com os mesmos digests retorna as decisões persistidas. A mesma revisão com aprovação ou evidência trocada falha. Para nova decisão, preparar nova revisão com confirmação explicitamente vinculada. Uma revisão de lote ou instante regressivo é recusado. Se fatos mudarem e voltarem ao valor anterior em lotes distintos, a revisão impede reaproveitar a aprovação anterior.
- Se o processo cair antes do commit, outro processo reabre e recupera o estado anterior. Se cair depois, a mesma entrada recupera o resultado confirmado. Os testes encerram subprocessos nos dois pontos e conferem tabelas, restrições e agregados após reabrir.
- A cópia sintética usa a API de backup SQLite em destino privado vazio, valida integridade e chaves estrangeiras, e nunca substitui uma cópia anterior. Reabrir a cópia como outra instância conserva o piso de revisões e bloqueios registrados nela. Um backup anterior pode perder decisões ou revogações mais recentes. A recuperação real terá de reconciliar com um checkpoint autenticado e com a maior revisão vigente antes de usar qualquer seleção. Não há garantia de durabilidade contra perda de energia ou restauração integral de um host.
- O relatório de um lote é histórico. Para elegibilidade renovada, reavaliar o relógio e as origens no novo lote. O relatório agregado não é uma autorização de migração.

## Contrato para a futura autoridade de emissão

A próxima interface deve receber por canal administrativo autenticado um candidato interno com ID opaco da licença e instalação, direitos reconciliados, vigência, revisão remota confirmada, revisão do lote, digest do caso e prova independente da decisão. Deve consultar o checkpoint atual e revalidar revogação, frescor, direitos e vínculo imediatamente antes de emitir. A confirmação deve identificar autoridade, finalidade e conjunto de evidências. A lista de elegíveis e o digest no SQLite de laboratório não têm essa autoridade.

A próxima etapa recomendada é homologar um adaptador de decisão verificável e um verificador Ed25519 isolado com fixtures, política monotônica e recuperação de revogação conhecida. A emissão operacional, a ativação do histórico privado real e a transição de binários permanecem decisões separadas.
