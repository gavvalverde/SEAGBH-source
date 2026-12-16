# SEG-01A · Distribuição controlada do Equipalvo

**Estado inicial bloqueado.** Não existe inventário de runtime real homologado nem liberação de artefato. `PLANO_BUILD` e `LIBERACAO` em `tools/distribuicao/politica.py` são deliberadamente ausentes. O spec para antes da Analysis e o Gerenciamento de Clientes recusa o envio de atualização. Um teste verde, um hash calculado localmente ou um recibo na pasta dist não habilitam distribuição.

## Inventário e fronteira de confiança

A entrada de distribuição é `SEAGBH.spec`. A versão anterior selecionava um banco e diretórios inteiros de backups e relatórios no computador do desenvolvedor. A substituição copia para uma árvore privada somente os arquivos individuais de `FONTES` e `RECURSOS`, mediante digest SHA-256 aprovado de cada um. Os demais arquivos do checkout não são percorridos. Na árvore preparada até um diretório vazio excedente causa recusa.

| Origem em src | Destino e justificativa |
|---|---|
| `seaghb_icon.ico` | Raiz e ícone do PE. Carregado por `main_qt.py`. |
| `ui/styles_dark.qss` e `ui/styles_light.qss` | Mesmos caminhos. Alternância de tema em `ui/main_window.py`. |
| `main_qt.py`, inicializadores e módulos de core e ui enumerados em FONTES | Ponto de entrada, atualização e worker, licença, banco e fechamento, backup, interface e abas sob demanda. A lista de 25 caminhos foi conferida pelos imports locais, inclusive relativos e tardios. Nenhum gerenciador administrativo é insumo. |
| Marca produzida na preparação | `equipalvo-origem.json` com commit, versão, variante e digest canônico dos insumos. Sua presença sozinha não comprova origem. |

A lista positiva para dependências é separada. Não existe permissão geral por DLL, extensão, diretório ou fornecedor. Um plano revisado precisa enumerar os pares coleção/destino, tipo e hash da origem em scripts, pure, binaries e datas da Analysis, além do prefixo PE e da sequência exata dos membros finais. A verificação ocorre após os hooks e antes de PYZ/EXE. Isso detecta arquivos indiretos, mas não torna seguro executar um hook malicioso. Exigir ambiente de build confiável, limpo, com ferramentas e wheels previamente verificados, sem dados privados ou credenciais de publicação. Evitar cache reutilizado e usar diretórios ancestrais controlados pelo operador. Alterar o spec ou o código da política equivale a alterar a raiz de confiança.

A barreira adota a estratégia de compartilhamento da H2A sem importar seu código. Os handles de arquivos permitem leitura e recusam compartilhamento para escrita e exclusão. Os handles de diretório recusam compartilhamento para exclusão e renomeação. A árvore preparada é conferida já sob os handles, antes da Analysis, após a Analysis e ao final do empacotamento. As origens de entradas autorizadas da Analysis e seus pais imediatos são presos antes da leitura para cálculo do hash e mantidos até o fim do empacotamento.

## Construção e publicação

1. A autoridade de build deve fixar a revisão de origem e a versão em uma referência revisada ou em CI confiável independente. O contrato atual aceita a variante `equipalvo-windows-amd64`, CPython 3.12.4+ da série 3.12 x64 em venv Windows e versão numérica em três componentes. Compara HEAD e hashes dos bytes de origem e lê a versão por AST. Não executar o módulo para obter a versão. Uma futura integração da referência de CI precisa evitar autorreferência de commit e impedir que o próprio candidato forneça a política. Não há leitura automática de parâmetros de aprovação do operador, ambiente ou sidecar.
2. A saída exige dist vazio. O spec dirige EXE para uma quarentena temporária irmã, confere o CArchive e prepara uma cópia e o recibo em outro diretório privado no mesmo volume. Confere o hash da cópia e conclui a escrita, sincronização e limpeza da quarentena antes de renomear o lote completo para **dist/equipalvo-validado/**. O Windows recusa substituir o destino existente. O par visível é SEAGBH.exe e inspecao-seg01a.json. Se o volume recusar a renomeação, a operação falha. Uma interrupção ou erro de limpeza pode deixar diretórios .seg01a-build-* ou .seg01a-lote-* ao lado de dist. São resíduos privados que podem ser removidos após confirmar o término do build. Somente o diretório final é uma saída de inspeção. A garantia diz respeito à visibilidade conjunta durante a operação, sem promessa de durabilidade em perda abrupta de energia.
3. O registro contém somente commit, versão, variante, SHA-256 do plano canônico, SHA-256 do executável e quantidade de membros. O plano cobre identidade, hashes de origem, conjunto da Analysis, hash do prefixo e sequência de membros com nome, tipo, tamanho e hash lógico. A codificação comprimida também fica vinculada pelo SHA-256 integral na publicação.
4. Uma segunda aprovação independente deve autorizar o plano, seu hash, URL HTTPS exata e digest integral. `tools/gerador_chaves.py` conserva a seleção, recálculo e validação do manifesto, depois exige `conferir_publicacao` imediatamente antes do PUT de atualização. Falha de importação, inspeção, identidade, acesso ou arquivo alterado impede o envio. As decisões de licenciamento e o cliente operacional não foram alterados.
5. Não existe uploader de GitHub Releases versionado neste fluxo. O gerenciador publica metadados de uma URL, sem transferir o EXE nem conferir os bytes já hospedados. Não impede uploads externos manuais, outros clientes ou operadores com permissão direta. Restringir permissões no provedor e exigir verificação do digest remoto e proveniência antes de autorizar uma release real. Não há aprovação automática, escrita de release ou alteração de regra remota nesta etapa.

## Perfil estático e limites

O leitor usa o layout de [CArchiveWriter](https://github.com/pyinstaller/pyinstaller/blob/develop/PyInstaller/archive/writers.py) e [CArchiveReader](https://github.com/pyinstaller/pyinstaller/blob/develop/PyInstaller/archive/readers.py). Suporta o subconjunto onefile PE32+ AMD64 com cookie de 88 bytes no fim, campos big-endian `!8sIIII64s`, Python 312 e python312.dll, entradas `!IIIIBc` com nome UTF-8 terminado em NUL e padding a 16 bytes. Exige limites, progresso, cobertura contígua, compressão zlib válida ou bytes diretos e coincidência com a referência. Não executa código, não usa marshal e não extrai arquivos. Limites de 256 MiB para o executável, 4 MiB para o índice, 8.192 entradas, 64 MiB por membro e 512 MiB expandidos acumulados. O EXE é lido em memória. A inspeção é síncrona.

O perfil rejeita tipos desconhecidos, links, dependências externas do CArchive, traversal, nomes de dispositivo, ADS, controles Unicode, formas não canônicas, aliases por caixa, superposição arquivo/diretório e caminhos ambíguos. São admitidos caminhos UTF-8 estáveis em NFKC e separadores Windows ou POSIX sem mistura. Caminhos de entrada recusam links, reparse points e arquivos com múltiplos hardlinks. No Windows, as áreas privadas usam mkdir 0700 e os testes conferem proprietário e DACL da árvore e do lote promovido. Os handles reduzem mudanças concorrentes nos objetos abertos. Diretórios abertos ainda podem receber novos filhos e ancestrais fora da área privada continuam sob responsabilidade do operador. Um hook em execução, outro processo com a mesma identidade ou um host comprometido pode exceder essa fronteira. O processo de build e a instalação das ferramentas precisam ser confiáveis.

O filtro de categorias privadas é adicional. PYZ, bibliotecas e base_library.zip são opacos e exigem digest aprovado. O resultado não comprova que um item aprovado por engano esteja livre de dados sensíveis. O prefixo PE é conferido por estrutura mínima e hash, sem validação de assinatura. Perfil com certificado anexado, rodapés extras, outra ABI, layouts divergentes ou artefato não reproduzível permanece bloqueado. Não desativar verificações para acomodar variação de timestamp, hooks ou assinatura. Homologar um perfil separado e confirmar assinatura e editor antes da distribuição.

## Validação e liberação futura

Executar na raiz com Python 3.12, sem instalar o PyInstaller.

```text
python -B -S -W error::ResourceWarning -m unittest -v tests.unit.test_distribuicao
```

A CI usa checkout esparso, token de leitura, Actions por SHA, temporários exclusivos e biblioteca padrão em Windows e Linux. O teste de spec fornece substitutos de Analysis, PYZ e EXE. Os dados têm cabeçalho e CArchive sintéticos, sem código de máquina funcional. A CI Qt existente testa o botão de publicação com transporte simulado. Nenhum teste usa o binário histórico. A CI não equivale a sandbox de rede do sistema operacional.

Antes de liberar, reconciliar a exposição histórica e retirar material de assinatura privado do cliente. Exigir plano independente, ambiente descartável homologado, proveniência da revisão, perfis reais de dependências e build reproduzível, assinatura, inspeção do artefato final, confirmação da URL e do digest remoto, aprovação humana e restrições ao upload direto. A barreira não autoriza H2B, H3 ou publicação.
