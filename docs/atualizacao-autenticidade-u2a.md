# K70-U2A — Contrato local de alvos de atualização

Base: `a2d64f2694d819f99e956f1a47edb4e062922401`. Complementa [K70-U2](atualizacao-autenticidade-proposta.md). Não altera o atualizador em uso, o formato Firebase, a GUI, o instalador ou a política de distribuição.

## Fronteira

A especificação [TUF, Targets](https://theupdateframework.github.io/specification/latest/) distingue caminho lógico do alvo, comprimento em bytes, hashes e campos customizados. A futura integração deve extrair os campos de uma única entrada autenticada pelo cliente TUF mantido, após a validação completa da cadeia e validade temporal. Não usar campos do manifesto Firebase, nome de arquivo fornecido pela rede ou booleanos de "assinatura válida" para substituir essa etapa.

O módulo puro `src/core/atualizacao_autenticidade.py` avalia exclusivamente o contrato de domínio:

- Escopo (produto, canal, plataforma, arquitetura) e caminho esperado fornecidos por configuração local confiável. Identificadores ASCII minúsculos e comprimento limitado. Caminho lógico relativo com separador /, segmentos limitados, comparação exata; não é caminho de disco nem autorização de URL.
- Comprimento inteiro positivo até 1 GiB (limite legado), SHA-256 hexadecimal minúsculo de 64 caracteres. Não verifica o conteúdo do arquivo. A futura integração deve verificar o comprimento e todos os hashes exigidos por TUF, além do SHA-256, sobre os bytes efetivamente usados.
- Objeto custom com exatamente produto, canal, plataforma, arquitetura e sequencia. Campos novos exigem evolução explícita do contrato. Sequência de release inteira de 1 a 2^63-1, independente de versão visual e das versões dos metadados TUF.
- Piso local vinculado ao mesmo escopo, de 0 a 2^63-1. Só aceita sequência estritamente superior; valores iguais são replay e inferiores são downgrade. Zero é apenas uma representação possível para bootstrap confiável explicitamente autorizado; ausência ou corrupção do estado jamais implica zero. O módulo não escolhe o piso, não o persiste nem o avança.
- Resultado imutável descreve um candidato compatível, não constitui uma capacidade ou prova de autenticidade. Não pode ser utilizado como autorização para executar ou instalar. O código não possui I/O, dependência externa, relógio, mecanismo de assinatura ou credenciais.

## Sequência de entregas e gates

U2B deve validar o adaptador de TUF com biblioteca mantida, dependências revisadas, repositório e chaves descartáveis, testes de assinaturas/papéis, expiração, rotação e mistura/replay. O plano de bootstrap local deve definir autoridade e raiz confiável e impedir fallback ao Firebase.

U2C deve definir armazenamento protegido e transação de aceitação: concorrência, persistência durável, corrupção, recuperação e migração. Não avançar o piso apenas pela seleção de um alvo. Antes de qualquer troca, registrar a autorização vinculada aos bytes e ao piso em transação recuperável; retries legítimos da mesma transação exigem identidade e estado persistente específicos, não exceção genérica à recusa de sequência igual. O rollback local de recuperação não reduz o piso. A implementação e a semântica final dessa transação exigem revisão separada.

U2D deve validar Authenticode do mesmo snapshot, com política de signatário independente de targets e requisitos de revogação/timestamp, em Windows. Integração e rollout somente após os gates de confiança, compatibilidade e homologação. Esses passos são proposta de divisão, não evidência operacional.

## Testes

`python -B -W error::ResourceWarning -m unittest -v tests.unit.test_atualizacao_integridade.AutenticidadeContratoTest` executa sete regressões puras. A suíte de atualização já pertence ao workflow backup-ui (Windows/Linux, Python 3.12); nenhuma alteração de workflow é necessária. Os testes usam apenas dados sintéticos e não carregam a aplicação, não consultam Firebase nem executam binários. Validação de contrato não certifica TUF, Authenticode, persistência, H3 ou #70.
