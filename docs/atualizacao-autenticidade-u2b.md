# K70-U2B — Laboratório TUF candidato (não homologado)

Base: `6c3ead47feb0442f0a0625089168da5fd242604d`. Continuação de [U2A](atualizacao-autenticidade-u2a.md). A implementação de referência é python-tuf 7.0.1, usando exclusivamente APIs públicas de `tuf.ngclient` e `tuf.api.metadata`. Nenhuma modificação do cliente operacional, build, Firebase, Authenticode ou trust anchor de produção.

## Dependências do laboratório

O arquivo `tools/homologacao_k70_u2/requirements-lab.txt` fixa seis versões e hashes das wheels para CPython 3.12 x64 Windows/Linux glibc, extraídos das páginas de publicação:
- https://pypi.org/project/tuf/7.0.1/
- https://pypi.org/project/securesystemslib/1.6.0/
- https://pypi.org/project/urllib3/2.8.1/
- https://pypi.org/project/cryptography/51.0.1/
- https://pypi.org/project/cffi/2.1.1/
- https://pypi.org/project/pycparser/3.12/

Os manifests dos tags upstream confirmam tuf -> securesystemslib e urllib3, extra crypto -> cryptography >=48, cryptography -> cffi >=2 em CPython 3.12. A candidata deve ser resolvida e conferida em ambos os sistemas (incluindo dependências transitivas, `pip check`, origem, inventário e avaliação de vulnerabilidades). Hash publicado não prova segurança do pacote. CFFI não apresenta atestado de proveniência na página consultada; não confundir o checksum com auditoria. Não instalar globalmente nem incorporar dependências no instalador atual.

## Ensaios propostos

O transporte em memória fornece apenas objetos de fixture para Updater; não acessa rede. Os signers Ed25519 são gerados por execução, em memória, com papéis distintos e root 2-de-3. Os metadados vinculam comprimento e SHA-256; consistent snapshots usa nomes versionados. A raiz inicial provém da fixture local, não do transporte. O contrato U2A recebe os campos da mesma entrada TargetFile retornada pelo cliente TUF. O resultado é descritivo, não autorização. Os bytes inertes nunca são executados.

Os quinze casos em `tests/unit/test_homologacao_k70_u2.py` cobrem fluxo nominal, papel incorreto, expiração dos três papéis online, comprimento excedido, mistura de metadados assinados de mesmo comprimento, adulteração de bytes, escopo e replay de sequência, raiz expirada, rotação com/sem os limiares anterior e novo e rollback de timestamp com cache da mesma fixture. O teste de cache não define o bootstrap ou a persistência do produto. Recuperação e falhas de relógio ainda precisam de cobertura adicional. A primeira CI (52751550650) instalou as seis wheels com hashes e pip check nos dois sistemas; 11/12 ensaios passaram em cada um. O caso que adicionava um byte foi recusado pelo limite de download (DownloadLengthMismatchError, não RepositoryError). A revisão separa essa recusa do teste de mistura de targets assinados de mesmo comprimento, sem alterar o cliente.

## Gate

Estado: primeira CI executada, revisão dos ensaios ainda pendente de nova execução nos dois sistemas. A CI dedicada foi autorizada pelo mantenedor e executa na branch de homologação, em PR e na main; somente leitura, checkout esparso, wheels fixadas e venv descartável. O aceite exige conferir os resultados nos dois sistemas e o HEAD revisado. Não abrir PR pronto para revisão antes das validações pertinentes nem promover artefatos de teste.

Com uma venv exclusiva de Python 3.12 x64, wheels previamente obtidas do índice oficial com hashes e área descartável, executar `python -B -W error::ResourceWarning -m unittest -v tests.unit.test_homologacao_k70_u2`. CI não deve ter credenciais persistidas, serviços Firebase, deploy, publicação, binários do produto ou dados reais. A aquisição de dependências pela rede é separada dos ensaios com transporte sintético; não comprova máquina offline. Não reduzir os requisitos caso a instalação falhe.

U2C deve fornecer cache protegido, política de bootstrap/migração, estado durável e exclusão mútua. A documentação oficial de Updater exige cache de uso exclusivo; a seleção de bootstrap e a validação de tempo confiável não podem ser delegadas à rede. Antes de integrar, revisar o transporte de produção (TLS, redirects, limites, origem, falha segura), clock, persistência do piso e Authenticode. https://theupdateframework.readthedocs.io/en/v7.0.1/api/tuf.ngclient.updater.html
