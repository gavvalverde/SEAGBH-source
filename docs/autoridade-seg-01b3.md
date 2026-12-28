# SEG-01B.3 · Autoridade administrativa sintética

Base SEG-01B.2. A autoridade não emite licenças, não abre rede, não recebe material operacional nem é importada pelo cliente distribuído.

## Fronteira de confiança

O administrador simulado aprova um candidato do seu próprio reconciliador e histórico, com snapshot de origem confiável injetado. O cliente fornece apenas desafio e identidade de instalação autenticada simulada. Nenhum fato de candidato recebido do cliente autoriza emissão. A atualização de fatos e revogações entra por operações administrativas explícitas; o laboratório não observa serviços externos automaticamente. A identidade e o relógio são pressupostos injetados, não autenticação real. Aprovação expirada, evidência remota com idade igual ou superior a 24 horas ou indisponibilidade não permitem emissão.

## Exclusividade e recuperação

A referência SQLite independente armazena o estado autoritativo completo (decisões, fatos, negativas, nonces e política de chaves); o espelho SQLite restaurável mantém cópia exata, com identidade e revisão. Ambos usam diretórios privados e transações BEGIN IMMEDIATE, sempre na ordem referência/espelho. Réplicas da mesma autoridade compartilham a mesma referência **e o mesmo espelho**, no mesmo host/volume local suportado. O ponto de linearização é o commit da referência. O espelho deve coincidir antes de operar. A reserva da decisão e o piso v2 são confirmados antes de entregar qualquer envelope. Uma falha após o primeiro commit pode perder a resposta, mas nunca torna a decisão reutilizável. O protocolo é de emissão no máximo uma vez, não de entrega exatamente uma vez. Não existe emissão de licença final.

Se o espelho retroceder, ou uma falha interromper os dois commits, a emissão é recusada até a ação administrativa explícita de reconciliação com a referência atual. Uma referência atrasada em relação ao espelho ou divergente na mesma revisão é recusada. A recuperação copia somente o estado da referência confiável. Não inicializar automaticamente ao faltar um banco. A restauração conjunta da referência e do espelho não é detectável por estes dois bancos; a referência é um substituto de laboratório para armazenamento externo independente, que deve ser protegido de rollback. Não é consenso distribuído, serviço remoto, HSM, nem prova de resistência a um administrador hostil ou perda de energia. Se a referência for perdida, não há procedimento automático de emissão.

Um checkpoint negativo conhecido é terminal. A revisão remota aumenta em uma revogação; a negativa não depende de aprovação. O protocolo v2 do cliente ainda possui janela de validade: revogar após a linearização de uma autorização já entregue não desfaz retroativamente essa autorização em trânsito. A implantação precisará definir consumo final na autoridade e revogação de licenças, sem pressupor atomicidade com a transação do cliente. Nova aprovação só substitui decisão pendente com lote crescente e instalação igual; não reabre licença consumida/bloqueada. Trocas de instalação exigem política posterior.

## Chaves

Somente chaves Ed25519 de laboratório injetadas em memória, distintas para autorização e checkpoint. A referência guarda somente material público, IDs e histórico de chaves. A rotação é corte simultâneo sem sobreposição, proibindo reutilização de IDs/material. Réplicas com configuração privada antiga não emitem. O verificador novo recebe apenas chaves públicas vigentes por canal confiável simulado. Um verificador antigo e desconectado ainda pode aceitar mensagens antigas não expiradas; a propagação/revogação de confiança em produção permanece fora do escopo. Nenhuma chave de licença é usada.

## Validação

A CI reaproveita o manifesto com hashes da SEG-01B.2, checkout esparso, Windows e Ubuntu, sem dados operacionais. O limite do laboratório é 2000 entradas por coleção e 4 MiB por estado; não há coleta automática de decisões/nonces, evitando esquecimento de replay. Os testes de falha distinguem rollback anterior ao commit de perda de resposta posterior ao commit.

A custódia real, autenticação de instalação, fonte de tempo, mecanismo de referência externa independente e política de migração dependem de autorização própria antes da SEG-02.
