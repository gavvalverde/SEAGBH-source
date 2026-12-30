# K70-U1-H2A — insumos da homologação congelada

**Escopo.** A base é `6d7495d6ecf69364010cad10d293c6826cf3c00b`. A preparação e os testes desta etapa operam sobre fontes e JSON inertes. O build e a execução dos executáveis de homologação exigem aprovações posteriores. Os módulos de produção e o `SEAGBH.spec` permanecem fora da configuração de homologação.

## Inventário e preparação

`tools/homologacao_k70_u1/preparar.py` declara a origem, o destino relativo e o SHA-256 dos insumos. A preparação normaliza CRLF para LF e grava exclusivamente em um diretório novo fora do checkout. Os arquivos de controle ficam na raiz e os insumos do executável ficam em `pacote/`.

```text
homologacao.spec
preparar.py
requirements-build-windows.txt
pacote/
  lancador.py
  variante.json
  core/
    __init__.py
    atualizacao.py
    _instalador_atualizacao.py
    _acl_historico_windows.py
    versao.py
```

- Os cinco arquivos de `core/` são os textos reais da base, sem alterações no comportamento. O lançador e os JSON das variantes são exclusivos do ensaio. Cada árvore recebe um único `variante.json`, o único recurso passado a `datas`. Os três arquivos na raiz controlam a preparação e o build.
- O validador recusa arquivos ou diretórios extras, arquivos ausentes, hashes divergentes, links simbólicos, junções, outros reparse points e arquivos com hard links. A lista de inclusão não tem globs e não copia diretórios do checkout. Assim, arquivos operacionais e credenciais ficam fora da árvore.
- O spec verifica a identidade do validador e valida toda a árvore antes de `Analysis`. `pathex` se restringe a `pacote/` e o spec passa uma lista explícita de exclusões. Entre as fontes aprovadas, a única referência a `core.licenca` está dentro da consulta ao Firebase no atualizador original. O lançador não chama essa consulta e o spec exclui o módulo. Os testes verificam essa fronteira por AST. A lista efetiva de módulos e recursos do executável terá de ser inspecionada antes da primeira execução.

Execute a preparação dos insumos a partir da raiz do repositório, com `$env:TEMP` em um caminho local confiável.

```powershell
& .\.venv\Scripts\python.exe -B -W error::ResourceWarning -m unittest -v tests.unit.test_homologacao_k70_u1
$arvore = Join-Path $env:TEMP ('k70-h2a-insumos-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $arvore | Out-Null
& .\.venv\Scripts\python.exe -I -B tools/homologacao_k70_u1/preparar.py anterior (Join-Path $arvore 'anterior')
& .\.venv\Scripts\python.exe -I -B tools/homologacao_k70_u1/preparar.py candidata (Join-Path $arvore 'candidata')
```

## Identidade e fronteira de confiança

O operador seleciona `anterior` ou `candidata` no comando de preparação e repete a identidade prevista no plano do ensaio ao solicitar o build. A validação exige exatamente o SHA-256 de `VARIANTES[variante_esperada]`. Nem o conteúdo de `variante.json` nem o nome do diretório escolhem a identidade. A troca pelos bytes legítimos da outra fixture é recusada nos dois sentidos. A seleção errada pelo próprio operador continua possível e deve ser conferida contra o plano.

A confiança começa em um checkout limpo do commit revisado e em um ambiente de build controlado. O [PyInstaller executa o spec como Python](https://pyinstaller.org/en/stable/spec-files.html#spec-file-operation). Por isso, a verificação que autoriza sua execução ocorre no processo pai.

1. O `preparar.py` do checkout lê o arquivo irmão versionado `homologacao.spec.sha256`. A referência contém 64 dígitos hexadecimais minúsculos e uma quebra de linha. Ela fica fora da árvore preparada e não pode ser indicada pela CLI. A preparação verifica o spec normalizado para LF antes de criar o destino.
2. A entrada de build relê a referência do checkout, valida os bytes exatos da árvore já preparada e abre todos os arquivos inventariados com [CreateFileW e FILE_SHARE_READ](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew). Com os handles abertos, repete as verificações e compara a cópia de `preparar.py` com a fonte revisada normalizada. Divergência ou conflito de compartilhamento impede iniciar o subprocesso. Os handles permanecem abertos até o retorno, inclusive no caminho de erro.
3. O pai passa ao spec a variante e o digest aprovado [após o separador `--`](https://pyinstaller.org/en/stable/spec-files.html#adding-parameters-to-spec-files). O spec exige ambos e verifica o SHA-256 da cópia do preparador antes de carregar os mesmos bytes. O validador repete a conferência da árvore antes de `Analysis`. O lock continua fixado no preparador e as versões instaladas são verificadas no spec.

Para uma alteração aprovada no preparador, primeiro revisar seus bytes LF e atualizar seu digest no spec. Depois revisar o spec final e atualizar `homologacao.spec.sha256` com o SHA-256 dos bytes LF. Cada mudança de referência exige revisão do conteúdo correspondente. Uma divergência interrompe o procedimento. Não recalcular pins automaticamente na preparação ou no build.

Os handles reduzem a janela entre conferência e uso para escrita, renomeação e exclusão comuns dos arquivos. A árvore inteira não é um snapshot atômico. Exigir diretórios e ancestrais locais protegidos por ACL, conta dedicada e ausência de escritores concorrentes. A criação com `mode=0o700` por si só não comprova essas permissões no Windows. Os hashes não autenticam o checkout, o interpretador ou as dependências contra quem possa substituí-los junto com as referências. Um operador capaz de executar outros comandos também pode ignorar o procedimento.

## Regressão local e CI

O workflow `.github/workflows/homologacao-k70-u1-ci.yml` executa a suíte em Windows e CPython 3.12 x64 em PRs para `main` e pushes em `main` que atinjam os insumos, fontes inspecionadas, testes, esta documentação ou o próprio workflow. Usa venv temporária sem pip, Actions por SHA e apenas leitura de conteúdo. A suíte usa a biblioteca padrão, por isso não depende da matriz de backup Qt. Não instala PyInstaller, não executa o spec nem o lançador e não gera artefatos.

As regressões cobrem as duas identidades válidas, substituições cruzadas, identidade desconhecida, adulterações, ausência do spec e referência externa inválida. A invocação é simulada com `subprocess.run` interceptado. Os testes Windows usam arquivos temporários e handles reais para verificar a revalidação, a recusa de escritores concorrentes e a liberação após falha. A inspeção por AST verifica a passagem dos argumentos no spec.

### Regressão de inventário no provisionamento U2C3B3

No PR #158, o commit `5473ed4bda1ab3bd2753e1f1b17936a7c98aef34` alterou o helper compartilhado `src/core/_acl_historico_windows.py`. A execução H2A [52799057479](https://github.com/gavvalverde/EQUIPALVO-source/actions/runs/52799057479) recusou corretamente o conteúdo fora do inventário (28 testes coletados, 20 erros); H2B depende de H2A. O commit corretivo `c3753d68e3f9bcaff38d986a416d54e111545a89` restaurou o helper integralmente à base `b004f9eb82a73e7fb7d83a840d14aa501890030a` e isolou a criação exclusiva no módulo experimental `atualizacao_trava.py`, fora dos insumos congelados. Nenhum pin, spec, preparador, teste de homologação ou workflow foi alterado. A regressão SQLite/Qt [52801677556](https://github.com/gavvalverde/EQUIPALVO-source/actions/runs/52801677556) confirmou 288 testes aprovados no Windows (2 skips) e 265 no Linux (25 skips), incluindo os três novos ensaios nativos Windows.

Como o diff corrigido deixou de atingir os caminhos monitorados por H2A/H2B, registrar esta regressão na documentação também solicita nova execução pelo gatilho já existente. A confirmação de H2A/H2B deve ser obtida no HEAD final do PR, inclusive a inspeção dos inventários de build; este registro não declara aprovação antecipada. Não reexecutar o SHA rejeitado como evidência da correção nem atualizar hashes para acomodar mudanças não aprovadas. H3 e qualquer execução dos binários permanecem separadas.

## Dependências e build futuro

O lock destina-se a CPython 3.12, Windows AMD64. Ele fixa **PyInstaller**, **pyinstaller-hooks-contrib**, **altgraph**, **packaging**, **pefile**, **pywin32-ctypes** e **setuptools**, com um SHA-256 de wheel oficial para cada pacote. Os hashes e as dependências condicionais de Windows foram conferidos pelos metadados públicos do PyPI. A venv de desenvolvimento é suficiente para rodar a suíte estática e não precisa de PyInstaller.

Após autorização do build, obter os wheels por canal oficial, conferi-los contra o lock e instalar em venv exclusiva com `--no-index --find-links <wheels-verificados> --only-binary=:all: --require-hashes`. Registrar Python, pip, PyInstaller, hooks, dependências, commit e hashes da árvore e do artefato. O spec confere a plataforma e as versões instaladas. A procedência depende da instalação com hashes verificados. [Release fixada no PyPI](https://pypi.org/project/pyinstaller/6.22.3/) · [Instalação com verificação de hashes](https://pip.pypa.io/en/stable/topics/secure-installs/)

**Somente após autorização separada para H2B**, usar a venv exclusiva de build verificada e o `preparar.py` do checkout revisado. O único procedimento admitido é chamar esse script com `--construir` para cada árvore já preparada. É proibido invocar o PyInstaller diretamente ou executar a cópia de `preparar.py` da árvore. No exemplo, `$pythonBuild` é o caminho absoluto do interpretador da venv de build e `$arvore` identifica o diretório privado da preparação.

```powershell
& $pythonBuild -I -B tools/homologacao_k70_u1/preparar.py --construir anterior (Join-Path $arvore 'anterior')
if ($LASTEXITCODE -ne 0) { throw 'Falha no build anterior' }
& $pythonBuild -I -B tools/homologacao_k70_u1/preparar.py --construir candidata (Join-Path $arvore 'candidata')
if ($LASTEXITCODE -ne 0) { throw 'Falha no build candidato' }
```

A entrada exige novos diretórios irmãos `anterior-build` e `candidata-build`, cada um com `work/` e `dist/`. Não reutilizar saídas de tentativas anteriores. H2B e a execução posterior em H3 continuam pendentes de autorização e validação.

O spec monta um **onefile** com console para diagnóstico e UPX desabilitado. Os diretórios de trabalho e saída do PyInstaller deverão ficar fora da árvore validada, com saídas separadas por variante. O modo onedir não representa a cópia isolada do executável que o instalador realiza. A configuração de produção sem console exige evidência separada. [Configuração onefile](https://pyinstaller.org/en/stable/spec-files.html#spec-file-operation)

Antes de executar qualquer artefato, conferir TOCs e a saída recursiva de `pyi-archive_viewer -l -r` contra o inventário aprovado, inclusive dentro do PYZ. Investigar cada membro inesperado, rejeitando os pacotes que incluam material operacional, módulos excluídos ou entradas fora da lista aprovada. Confirmar que a identidade de cada variante e o SHA são distintos. A suíte estática não prova o conteúdo final, o bootloader, a disponibilidade das DLLs, a independência do pai ou o estado do Windows após a troca. [Inspeção de arquivos PyInstaller](https://pyinstaller.org/en/stable/advanced-topics.html#using-pyi-archive-viewer)

## Protocolo do ensaio posterior

Usar VM descartável e sem saída de rede, com conta dedicada e NTFS local. A árvore e o perfil devem estar sob controle exclusivo do operador do ensaio. A validação de caminhos e hashes pressupõe que outro processo com a mesma autoridade não altere os insumos entre a verificação e o uso.

Os artefatos aprovados serão identificados pelos JSONs `anterior` e `candidata`, com versões sintéticas distintas. Ambos terão o nome de saída `SEAGBH-HML-K70-U1.exe` em diretórios diferentes. Para o ensaio, a cópia anterior ocupa esse nome numa pasta nova `seagbh-hml-k70-u1-*`. A candidata fica ao lado como `candidato.bin` e serve de entrada para o snapshot. O `laboratorio.json` daquela pasta identifica o produto e os dois hashes registrados após a inspeção, com as chaves `produto`, `anterior` e `candidata`.

| Modo | Comportamento esperado |
| --- | --- |
| Inicialização normal do executável congelado | Verifica a própria identidade e o SHA esperado, registra variante, PID, PPID e nome da extração e encerra de forma controlada. |
| Agendamento | A variante anterior chama `aplicar_atualizacao` com o candidato local e sai do processo pai. O instalador original prepara o snapshot e inicia sua cópia `worker.exe`. |
| Despacho do auxiliar | Usa o mesmo argumento único e a função `executar_worker` do instalador. O lançador confere o pedido e recusa destinos com outro nome ou outros hashes. |
| Reinício | Somente a variante candidata, com SHA confirmado, registra o evento de reinício ao receber `--updated`. |

Os registros são locais e identificam os processos da fixture. O ensaio seguinte deve verificar o encerramento do pai, a extração independente, a troca e o backup por SHA, a resposta a bloqueio e interrupção e o conjunto de arquivos após cada falha. O lançador representa a inicialização mínima da fixture. A inicialização completa do produto e a saúde da GUI e do banco exigem outra homologação.

## Material HMAC legado

A leitura estática de `src/core/licenca.py` mostra material simétrico incorporado e usado como chave de HMAC na emissão e na verificação de licenças. A classificação é **segredo operacional legado de licenciamento**. Ele não é uma chave pública, um identificador ou um simples recurso visual. O fato de estar embutido em fonte é um risco de exposição e deve ser avaliado separadamente. Esta inspeção não estabelece distribuição efetiva, acesso indevido ou comprometimento. A homologação exclui o módulo inteiro e não usa nem reproduz o valor.
