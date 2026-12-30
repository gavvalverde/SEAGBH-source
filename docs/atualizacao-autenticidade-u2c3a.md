# K70-U2C3A — Marcos de histórico e contrato de âncora independente

Base `0d8244f3774c0ce2bb5328cb2c8f85a4bd2b2ce3`. Continuação de [U2C2](atualizacao-autenticidade-u2c2.md). PR #149, CI 52759397288: 205/205 Windows, 202/202 Linux, três skips exclusivos do Windows. CI pós-merge 52759952447 e 52759952444 aprovadas. Implementação experimental, sem autorização de instalação.

## Modelo de ameaças e opções

| Ameaça | Controle pretendido | Limite |
|---|---|---|
| Outro usuário comum escreve no estado/cache | Diretório privado, ACL e ancestrais verificados | Não protege contra o próprio SID autorizado |
| Alias, junction, hardlink, substituição de nome | Handles, identidade do objeto/volume e rejeição de reparse points | Verificação de caminho isolada não elimina TOCTOU |
| Atualizadores concorrentes | Exclusão no ciclo físico, CAS no diário | Lock SQLite não cobre troca do binário |
| Restauração de imagem antiga ou prefixo válido | Âncora independente autenticada e atual | Hash/DPAPI/ACL no mesmo disco não comprovam frescor |
| Administrador comprometido, reset de TPM, reinstalação | Autoridade separada, reaprovisionamento e política de recuperação | Não alegar proteção contra controle integral do cliente |

A opção preferencial a investigar é âncora de registro por instalação, fora do domínio de rollback do disco (serviço independente com CAS e histórico imutável), com inscrição vinculada à identidade aprovada do dispositivo, autenticação, frescor e separação do publicador. Não escolher fornecedor nem criar serviço nesta entrega. A alternativa TPM 2.0 demanda validar comandos/políticas permitidos pelo Windows TBS, disponibilidade real, provisionamento, clear/reset, desgaste e recuperação; contador sozinho não vincula digest ou escopo. HSM, TPM, DPAPI, credenciais ou rede não foram usados. Sem autoridade disponível, preservar instalação existente e bloquear atualização; não fazer fallback para metadados legados.

## U2C3A implementada

`DiarioAtualizacao.marco()` calcula SHA-256 incremental na mesma transação de leitura que revalida todo o diário. Formato v1: prefixo ASCII equipalvo:diario:v1 seguido de LF; por evento em revisão crescente, JSON ASCII compacto (lista [revisao,tipo,identificador,dados], dados é string JSON canônica), seguido de LF. Nenhum hash de páginas SQLite, mtime ou serialização de objetos Python. O resultado contém revisão, PisoAtualizacao (escopo e sequência), caminho lógico e digest de todo histórico. O cálculo é linear, não altera esquema, mantém leitura normal e CAS existentes. Uma cópia fisicamente diferente com o mesmo histórico pode ter o mesmo marco, de propósito.

`comparar_ancora` compara um marco local com uma observação externa, identificada por inscrição opaca de 128 bits não nula. O identificador esperado deve vir de configuração confiável independente do disco restaurável; não derivar da própria base nem da resposta externa. A observação externa deve ser fresca e autenticada pela camada futura. COINCIDENTE exige igualdade integral de revisão, piso/escopo, caminho e digest, mas não autoriza instalação. INDISPONIVEL, VINCULO_DIVERGENTE, LOCAL_ANTERIOR, LOCAL_ADIANTADO e HISTORICO_DIVERGENTE são classificações diagnósticas, não instruções de reparo. Nenhuma delas permite sobrescrever âncora, diminuir piso ou reinicializar. Nenhum provedor implementado. Não usar igualdade entre dois objetos construídos localmente como prova independente.

## Protocolo futuro (proposta, não implementado)

- Inscrição inicial separada do fluxo normal: autoridade independente valida instalação/bootstrap e associa o primeiro marco; ausência de diário ou âncora nunca autoriza novo registro. Reinscrição/recovery exige decisão explícita e piso mínimo comprovado; separar papéis de targets, administrador do diário e operador da âncora.
- Antes de mudança, adquirir exclusão física e consultar âncora autenticada/fresca; reconciliar apenas estado exatamente conhecido. Um serviço deve garantir CAS monotônico e registrar intenção durável vinculando inscrição, marco anterior, sucessor e evento exato autorizado (inclusive UUID), antes de commit local. Validar transição e candidato, não confiar em digest proposto por chamador não autorizado.
- Após commit local durável, confirmar o sucessor exato por CAS da intenção. Nenhuma ação física de atualização antes de confirmar a preparação em ambos. Encerramento também precisa de confirmação coordenada. Uma intenção pendente deve bloquear outras operações; não basta observar revisão local maior. Recuperação deve lidar com intenção gravada sem commit, commit sem confirmação, resposta perdida, armazenamento ausente/corrompido e conflito. Só reconciliar o evento exato registrado, com verificação atual das precondições e estado físico; caso contrário intervenção. Não há transação distribuída implementada, nem recuperação automática nesta etapa.
- U2C3B: validar NTFS local, SID/ACL inclusive ancestrais e objetos, identidade por handle, reparse e hardlinks, exclusão com handle de lock que não possa ser substituído e que permaneça até término da seção crítica; validar cache TUF, diário e journal, não confiar em existência de .lock. O módulo ACL legado é referência, não certificação do novo armazenamento. Não integrar a U2C2 ao instalador sem esse gate. Homologar com segunda identidade Windows, falha/reboot e ambiente isolado.
- U2C3C (condicional): implementar e testar provedor independente e protocolo de coordenação somente após escolha/autorização de infraestrutura, identidade e custódia. Sem essa decisão, manter atualização autenticada fora de produção. U2D ainda exigirá Authenticode e política de signatário.

## Validação

12 novos testes AncoraAutenticidadeTest: vetor canônico, estabilidade após VACUUM, restauração integral do banco antigo, truncamento válido com piso igual, históricos distintos com revisão/piso/estado iguais, marco local adiantado, ausência de âncora, vínculo/escopo/caminho divergentes, piso/digest divergentes, tipos inválidos, histórico inválido e arquivo ausente. São fixtures locais: a observação externa é simulada em memória, não há TPM, servidor, credencial, rede ou prova de segurança operacional. A CI backup-ui existente executará os testes nos dois sistemas; sem mudança de workflow. Validar revisão convencional no HEAD final e auditoria complementar no chat.

Referências oficiais: [TPM no Windows](https://learn.microsoft.com/en-us/windows/security/hardware-security/tpm/trusted-platform-module-overview), [TBS](https://learn.microsoft.com/en-us/windows/desktop/tbs), [reparse points](https://learn.microsoft.com/windows/desktop/FileIO/reparse-points-and-file-operations), [identidade e número de links](https://learn.microsoft.com/pt-br/windows/win32/api/fileapi/ns-fileapi-by_handle_file_information), [LockFileEx](https://learn.microsoft.com/en-us/windows/desktop/api/fileapi/nf-fileapi-lockfileex). Nenhum serviço externo, ACL operacional, banco de negócio, política Firebase ou executável foi alterado.
