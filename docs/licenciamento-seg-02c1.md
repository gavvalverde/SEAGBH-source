# SEG-02C.1 · Autoridade de licenciamento sintética

Implementa apenas a fronteira de laboratório da SEG-02B. Não é um serviço, não tem HTTP, não autentica administradores, não acessa Firebase/Supabase, não integra o cliente, não migra licenças comerciais e não escolhe HSM/KMS. Os métodos de cadastro, referência, provisionamento e revogação pertencem a um chamador administrativo confiável. O relógio é injetado e precisa ser confiável; não é o relógio recebido de um dispositivo.

## Custódia e prova de posse

Raiz provisionada externamente, manifesto inicial assinado fora da autoridade (revisão 1, exatamente uma chave por papel). A autoridade recebe um callable de assinatura por papel e kid; verifica a assinatura devolvida contra a chave pública autorizada, inclusive em falha ou troca de provedor. Nenhuma chave privada é carregada ou persistida pelo módulo. A separação de permissões efetiva, auditoria, hardware e autenticação do adaptador ainda precisam de implementação. Não há rotação nesta subetapa; manifesto expirado bloqueia emissão.

Cadastro administrativo prévio vincula licença, dispositivo e chave pública. Desafio aleatório de 256 bits, persistido, validade máxima de 60 s, mensagem ASCII canônica precedida de Equipalvo/lab/v2/prova-posse e byte NUL; vincula autoridade, empresa, licença, dispositivo, hash da chave pública, manifesto, nonce e janela temporal. A assinatura Ed25519 comprova controle da chave cadastrada, não identidade física do computador nem hardware não exportável. Prova inválida não consome desafio; tentativa válida bem-sucedida consome no commit. Limite de desafios pendentes 2000, limpeza de expirados apenas com relógio não regressivo. Rate limiting e autenticação de transporte não implementados.

## Consistência e revogação

Reutiliza RegistroAutoridade da SEG-01B.3 em diretórios dedicados e identidade lab-seg02c-UUID, sem compartilhar dados de migração. Mesmo esquema estrutural com namespace separado; referência SQLite e espelho local, locks BEGIN IMMEDIATE em ordem fixa, comparação de revisão e bytes, commit da referência antes do espelho. A reserva da vaga, revisão por ativação, digest do estado e consumo do desafio são gravados na mesma transação. Não há saída positiva antes dos dois commits. Em falha de assinatura a transação reverte. Falha após commit da referência pode perder resposta; reconciliação explícita recupera espelho e desafio consumido. Novo desafio pode renovar a mesma vaga sem reservar outra. A referência atual é consultada fora do pacote recebido; estado anterior deixa de ser aceito nessa referência. Ambas as bases restauradas juntas, alteração hostil do host ou substituição da raiz não são detectáveis pelo mecanismo.

Emissão de documentos do perfil v2 com direitos escolhidos pela administração, vigência de autorização/ativação/estado limitada a 72h, fim comercial, manifesto e chaves. Licença e ativação são reemitidas ao renovar, o ID da ativação permanece. O número de dispositivos é limitado pela reserva transacional, não por quantidade de UUIDs cadastrados. Sem liberação de vagas, transferência, mudança comercial, rotação ou reativação terminal nesta subetapa. Limites de laboratório: 2000 licenças/dispositivos por coleção e 4 MiB no registro; não são metas de escala.

Revogação terminal bloqueia todas as emissões de uma licença e cancela desafios pendentes, mesmo sem custódia disponível; a referência interna marca bloqueio terminal sem assinar. Publicação de negativa assinada independente de autorização, regularização de 24h, propagação autenticada, rotação e recuperação da confiança pertencem à SEG-02C.2. O cliente desconectado não observa alterações posteriores; não se afirma revogação offline instantânea. A referência interna requer manifesto vigente, não é canal operacional de entrega de negativas.

## Testes

CI Windows e Ubuntu Python 3.12, checkout esparso, mesmas wheels com hashes da SEG-02B. Testes com chaves efêmeras, competição de duas threads com conexões SQLite independentes, restauração via backup SQLite, falha simulada após commit, verificação ponta a ponta com SEG-02B. Não é teste de concorrência entre hosts, crash real ou custódia operacional.
