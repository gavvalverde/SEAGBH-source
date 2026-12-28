# SEG-01B.2 · Autorização administrativa v2 em laboratório

O adaptador verifica uma aprovação Ed25519 independente e um checkpoint de estado antes de registrar uma autorização de migração sintética. A aprovação de laboratório termina nesse registro. Emissão de licença, alteração de licenças existentes e integração com cliente, gerenciador e Firebase ficam fora do componente.

**Dependência.** O PR é empilhado sobre o PR #103 em `3c7dc65c78395d813a5802c975c0875742cc3436`. Reutiliza seu histórico privado, seus lotes e suas evidências. A API `candidato_atual` acrescenta uma leitura dentro da transação de histórico e da leitura SQLite derivada. Confere que os dois grupos, a revisão, o quadro remoto e o digest continuam os da avaliação vigente, que o caso é elegível e que inexiste bloqueio. No momento de integrar, a base precisa conter o contrato do #103, preservando a revisão das mudanças de ambos.

## Contrato criptográfico

| Campo | Regra |
|---|---|
| `protocolo`, `tipo`, `finalidade` | Versão inteira 2 e vocabulário fechado. Autorização de migração, licença de laboratório ou checkpoint de revogação. |
| `autoridade`, `kid` | Identificadores sintéticos. Resolvidos na configuração pública confiável por tripla tipo, autoridade e chave. |
| `emitida_em`, `valida_ate` | Segundos UTC inteiros. Intervalo com início inclusivo e fim exclusivo. Autorização limitada a 120 s e checkpoint a 60 s. A tentativa também expira em 60 s. |
| `fatos` | Licença opaca e instalação, plano, direitos, início e fim de vigência, revisão do lote, revisão remota e SHA-256 de evidência. No laboratório, o direito permitido é `equipalvo:uso`. |
| `desafio` | 256 bits aleatórios em hexadecimal. Obrigatório na aprovação e no checkpoint. Vincula a resposta à tentativa, à licença e à instalação autenticada no contexto simulado. |
| `decisao` | Identificador da decisão administrativa na autorização ou envelope sintético de licença. A persistência deduplica por autoridade e decisão. |
| `estado`, `piso_protocolo` | No checkpoint, estado ativo, revogado ou excluído e piso de protocolo. Revogação ou exclusão conhecida é terminal nesta etapa. |

O envelope entrega corpo canônico em bytes e assinatura de 64 bytes. O perfil de laboratório limita o corpo a 4 KiB, usa JSON ASCII em ordem lexicográfica de chaves e rejeita valores, tipos ou campos alheios ao esquema, números não inteiros e chaves duplicadas. A serialização precisa coincidir byte a byte. O perfil é restrito a campos conhecidos e valores sintéticos. Não define interoperabilidade JCS geral. A validade temporal da aprovação também é limitada pela vigência dos direitos.

A mensagem assinada é o prefixo de domínio seguido pelo corpo. Os três prefixos, terminados em byte NUL, são `Equipalvo/lab/v2/autorizacao-migracao`, `Equipalvo/lab/v2/licenca` e `Equipalvo/lab/v2/checkpoint-revogacao`. A chave pública de 32 bytes vem somente da configuração do verificador. O conjunto de confiança recusa o mesmo material em domínios diferentes. A validação de licença sintética comprova apenas o contrato criptográfico e temporal do envelope, sem conceder acesso, executar fluxo operacional ou decidir estado de revogação da aplicação. [Ed25519 na biblioteca Cryptography](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/) · [RFC 8032](https://www.rfc-editor.org/rfc/rfc8032)

## Precedência, monotonicidade e recuperação

1. O chamador configura a instalação autenticada e um relógio confiável de laboratório. Cada tentativa gera um desafio aleatório, tem uma janela curta e é consumida mesmo diante de erro. Autoridade indisponível, checkpoint ausente, assinatura inválida ou desafio errado recusam a migração. O adaptador tem uma política única v2 e não possui rota HMAC.
2. O checkpoint autenticado chega antes da aprovação. Estado revogado ou excluído é registrado em transação mesmo se a aprovação estiver ausente. O bloqueio pertence à licença, sobrevive ao fim de validade da mensagem e nunca é limpo por um checkpoint ativo. Na ausência de bloqueio, as revisões do lote e do remoto, o instante observado e o piso não podem regredir. Na mesma revisão de lote, fatos divergentes são recusados. A troca de instalação de uma licença conhecida exige procedimento administrativo separado.
3. A aprovação também precisa ser válida para o desafio, autoridade, versão, prazo e instalação. A operação consulta o candidato vigente no SQLite de reconciliação e exige os mesmos fatos no candidato, checkpoint e aprovação. Elegibilidade isolada, booleano do candidato, alteração de direitos e concessões de outra instalação não são suficientes. Durante o consumo, uma nova transação confirma que o checkpoint esperado ainda é o vigente e que não surgiu bloqueio. Essa transação consome a decisão e eleva o piso para 2.
4. A autorização não funciona offline. Reabrir o SQLite mantém as decisões, pisos e negativas conhecidos. Se a base inteira for restaurada de backup anterior, ela pode perder informação. Nenhuma resposta anterior pode habilitar migração porque precisa do desafio da tentativa corrente e de um checkpoint fresco. A autoridade que responde precisa consultar estado vigente e conservar um piso e um registro de decisões independentes do backup local. A proteção contra restauração integral depende dessa autoridade ter dados atuais e não reemitir decisões consumidas. A proteção não cobre autoridade comprometida ou substituição conjunta do SQLite, verificador e configuração de confiança.
5. Os testes usam chaves privadas efêmeras apenas na fixture de autoridade. A fixture simula mensagens assinadas, sem autenticação de rede, emissor operacional, persistência remota ou revogação real. A implantação deverá autenticar instalação e transporte, separar custódia de chaves e fixar fonte confiável de tempo, checkpoint autoritativo e registro de decisões.

## Validação

A matriz usa Windows e Ubuntu com CPython 3.12 AMD64, checkout esparso e permissão de leitura. O ambiente instala somente wheels com versões e hashes do PyPI em venv descartável e verifica a resolução com `pip check`. O teste usa somente dados sintéticos e não chama serviços operacionais. [Wheels Cryptography](https://pypi.org/project/cryptography/51.0.1/#files) · [Wheels CFFI](https://pypi.org/project/cffi/2.1.1/#files) · [Wheels pycparser](https://pypi.org/project/pycparser/3.12/#files)

```text
python -B -W error::ResourceWarning -m unittest -v tests.unit.test_autorizacao_v2 tests.unit.test_reconciliacao_laboratorio tests.unit.test_historico_licencas
```

As regressões incluem chave errada, assinatura truncada, adulteração, JSON ambíguo, versão desconhecida, instalação ou direito divergente, expiração, ausência de autoridades, revogação conhecida após reabrir ou reiniciar, checkpoint regressivo, tentativa de downgrade, disputa com checkpoint novo, repetição e restauração de backup.

**Próxima etapa proposta.** Implementar a autoridade simulada com checkpoint e consumo de decisões duráveis em outro armazenamento, mais testes de concorrência entre réplicas, recuperação sincronizada, alteração autorizada de instalação e rotação de chaves. Fixar o formato interoperável e a política de tempo antes de integrar o cliente. A primeira emissão operacional exige autorização própria.
