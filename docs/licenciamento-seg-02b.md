# SEG-02B · Perfil de licenciamento v2 (contrato candidato)

Verificador puro em tools/licenciamento_v2, fora da distribuição e sem chamadas do cliente. Não existe emissor, chave privada operacional, integração, cadastro de raiz, autorização de acesso ou atualização do Firebase neste PR. O domínio lab anterior não é aceito.

## Formato interoperável

Envelope em bytes ASCII: EQ2.BASE64URL(corpo).BASE64URL(assinatura). Base64url sem padding, representação canônica RFC 4648 (reencode obrigatório). Corpo JSON ASCII, chaves em ordem lexicográfica, sem espaços, chaves duplicadas, floats ou constantes não JSON. Tipos e vocabulário fechados; não é JCS geral. Máximo de 16384 bytes no manifesto, 4096 nos demais, 22000 no envelope. Ed25519 puro conforme RFC 8032; assinatura de 64 bytes sobre ASCII Equipalvo/v2/ + tipo + byte NUL + corpo. Não há algoritmo selecionável, chave embutida confiável ou fallback HMAC. Hash SHA-256 em hex minúsculo do envelope inteiro, incluindo assinatura e prefixo. IDs são UUID não nulos, canônicos em minúsculas; segundos UTC inteiros positivos até 4102444799; revisões inteiras positivas até 2^53-1.

Todos os corpos têm v=2, tipo, autoridade, kid e emitida_em. O vínculo completo é empresa, licenca, ativacao, dispositivo, posse_sha256 (SHA-256 da chave pública de posse em representação bruta; a prova criptográfica do dispositivo não é implementada aqui). O código fixa as listas exatas de campos:

| Tipo | Campos adicionais |
| --- | --- |
| confianca | revisao, expira_em, chaves (lista de 4 a 32 registros kid, papel, publica hex de 32 bytes, inicio, fim) |
| licenca | empresa, licenca, revisao, plano, direitos (apenas equipalvo:uso), limite (1..2^31-1), inicio, fim |
| ativacao | vínculo completo, revisao, licenca_sha256, inicio, fim |
| estado | vínculo completo, revisao, licenca_sha256, ativacao_sha256, situacao, revogada_em, regularizar_ate, expira_em |
| autorizacao | vínculo completo, estado_sha256, inicio, fim |

Licença vitalícia tem fim null; outras têm fim inteiro. Ativação tem validade finita. Estado ativo exige datas de revogação nulas; regularizacao exige revogada_em e regularizar_ate com intervalo máximo de 24h a partir da revogação, e autorização assinada que não ultrapasse o prazo. Revogada/excluida bloqueiam; o verificador não transforma uma negativa em concessão. A licença não basta para acessar, nem comprova reserva de vagas ou isolamento multiempresa.

## Confiança, revisão e tempo

Raiz pública provisionada externamente por autoridade e kid; manifesto assinado pela raiz, máximo 30 dias (proposta a homologar), com quatro papéis exclusivos de chaves públicas e sem reutilização de material/ID dentro do manifesto, inclusive raiz. Cada documento precisa de chave do papel correto, válida na emissão e no instante da verificação. Rotação por manifesto novo, remoção de chave corta confiança nela; para evitar interrupção, reemitir os documentos afetados antes do corte. Não há rotação da raiz, atualização de confiança automática nem detecção de reutilização entre manifestos aqui; a autoridade deve conservar histórico de chaves e revisar o procedimento de corte.

Contexto imutável exige identidade autenticada, tempo confiável, bloqueio terminal conhecido e duas referências exatas (revisão e digest do manifesto e do último estado aceito). A validação exige coincidência exata, não apenas revisão maior. O chamador deve obter e persistir essas referências independentemente do pacote candidato, atomicamente, com prevenção de rollback e conflitos. Não construir Piso a partir do pacote apresentado pelo cliente. Não existe bootstrap/aceitação de revisão nova neste componente. A próxima integração precisa receber negativas assinadas mesmo sem autorização e preservar bloqueio terminal mesmo depois da expiração e da rotação. A validação atual rejeita estado negativo antes de aceitar os demais documentos, mas não registra a negativa. Reativação de estado terminal exige novo identificador e autorização administrativa; suspensão em regularização pode ser substituída por estado ativo mais novo mediante atualização confiável do piso. A revisão de estado é por vínculo; autoridade deve propagar revogação de uma licença a todas as ativações.

Intervalos [inicio,fim), sem tolerância extra. Estado e autorização têm janela máxima de 72h; autorização vincula estado exato e não ultrapassa vigência comercial, ativação, expiração do estado ou regularização. O prazo retornado também é limitado pela vigência do manifesto e das quatro chaves. Proposta de 72h/24h mantém os limites comerciais máximos do legado, não promete acesso offline instantaneamente revogável. Não há fonte de relógio real, proteção contra administrador hostil, persistência, reserva atômica, prova de posse ou atualização de checkpoints; não usar Evidencia diretamente para abrir a UI. Uma autoridade comprometida pode emitir dados falsos. Um cliente sem conectividade não conhece uma revogação posterior ao último estado observado.

## Validação

CI independente em Windows 2022 e Ubuntu 24.04, Python 3.12 x64, rodas com hashes existentes, checkout esparso, sem credenciais persistidas. Chaves privadas somente efêmeras nas fixtures. Testes constroem envelopes independentemente do parser. Vetores interoperáveis de outro runtime, política de bootstrap, autenticação e custódia são critérios posteriores à homologação; não há alegação de certificação.

Referências normativas: https://www.rfc-editor.org/rfc/rfc8032.html e https://www.rfc-editor.org/rfc/rfc4648.html.
