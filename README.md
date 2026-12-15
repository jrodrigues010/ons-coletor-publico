# Coletor público de dados ONS

Coleta dados abertos do ONS, valida referências e prepara uma janela de sete dias
com uma versão de recuperação. Não contém o site Energia Agora, autenticação,
credenciais, banco de usuários, Worker nem publicação no Cloudflare.

## Estado da publicação

Coletor publicado e habilitado em 10/12/2026. Duas execuções reais concluídas:

- [Primeira coleta e publicação](https://github.com/jrodrigues010/ons-coletor-publico/actions/runs/48614818054)
- [Retomada da base existente](https://github.com/jrodrigues010/ons-coletor-publico/actions/runs/48615206425)
- [Pacote público atual e recuperação](https://github.com/jrodrigues010/ons-coletor-publico/releases/tag/ons-data-state)

A etapa opcional de sincronização envia somente dados validados a um endpoint restrito do painel. Ela exige habilitação e chave própria; não publica código nem administra usuários.

## Conteúdo público

- Código Python de transformação/validação e os testes com dados fictícios.
- Workflow e dependências. Cadastro de referência: região, código ONS e CEG de 145 perfis.
- Após habilitação separada: pacote de dados públicos ONS tratados, incluindo nomes
  das usinas, geração horária programada/verificada/solicitada, motivos, CVU,
  disponibilidade, referências, hashes e cobertura. Logs do workflow são públicos.
- Quem acessar o repositório público poderá baixar/copiar esses dados e o código.
  Remover versões da origem não revoga cópias já baixadas por terceiros.

## O que permanece privado

Código/visual do painel, usuários, senhas, cookies, identificadores da conta Cloudflare,
banco D1, configurações de implantação, certificados, arquivos pessoais e rotina do Mac.
Não é usada senha de usuário nem token de administração Cloudflare. A integração usa uma chave exclusiva de ingestão, guardada como GitHub Secret, com permissão somente para dados térmicos. O token automático do
GitHub tem permissão apenas de conteúdo no repositório do coletor durante a execução.

## Executar localmente

Python 3.14. Instale `python -m pip install -r requirements.txt`.

```
python -m unittest discover -s tests -v
python collector.py collect --output candidate
python collector.py validate candidate
python collector.py pack candidate state.tar.gz
python collector.py unpack state.tar.gz restored
```

Na coleta seguinte, use `--state restored` e um novo diretório de saída. Nunca
execute contra uma base de produção: a saída deve ser nova. Falhas preservam a base anterior.

## Contrato de dados

`current/` contém `history/index.json`, os perfis horários e `details.json`.
`previous/` guarda exatamente um snapshot anterior (histórico + CVU + disponibilidade).
`manifest.json` contém SHA-256 de todos os arquivos. Limite total: 20 MB descompactados
ou 10 MB compactados. A primeira execução usa a própria base como recuperação inicial,
explicitamente sinalizada; não inventa um snapshot anterior. Uma coleta idêntica
não substitui a recuperação. Revisões das fontes são compartilhadas dentro da coleta.

Sete dias são os últimos **completos disponíveis**, não necessariamente ontem até D-7:
24 horas por perfil vigente. O estado anterior preserva a cobertura das datas já
validadas. Uma entrada exige identidade térmica válida e dia completo. Uma saída
de cobertura exige duas datas consecutivas completas com a mesma população.
Ausências isoladas e dias parciais ficam pendentes. O retorno exige um dia completo.
A perda de um subsistema ou alteração acima de 10% (mínimo de dois perfis)
interrompe o avanço naquela data. A saída indica ausência na série do ONS,
sem afirmar desativação física. O cadastro inicial também valida pacotes legados.
O manifesto contém a vigência de cada perfil dentro dos sete dias.
Portocém I (N, CEG UTE.GN.PA.037748-1.02, código de planejamento vazio)
consta com 24 horas desde 11/12/2026 no CSV revisado do ONS. Lacunas de CVU/disponibilidade são `null`, jamais zero presumido. CVU deve
abranger a data da apuração e a disponibilidade corresponde à mesma hora/CEG.
Capacidade por CEG não é somada novamente para cada perfil de despacho.

A programação térmica agregada tem 48 patamares de 30 minutos. O pacote mantém a
cobertura NÃO homologada com a curva instantânea: não habilita novos desvios entre
universos diferentes e não muda cálculos do painel. Não é telemetria por usina.
O quadro diário legado por modalidade do painel não faz parte deste coletor.

## Gratuidade e controles de ativação

O job só começa em repositório público, no nome aprovado e no commit aprovado,
com `ONS_COLLECTOR_ENABLED=true`. Runner padrão Ubuntu; sem Actions artifacts,
sem cache persistente, sem serviço pago. A distribuição usa um único Release de dados,
com um arquivo contendo as duas versões. Durante promoção podem coexistir dois
arquivos; o anterior só é removido depois da verificação do novo ponteiro.

As variáveis são vazias por padrão e nada é ativado apenas por copiar estes arquivos:

- `ONS_APPROVED_REPOSITORY`: repositório que for revisado.
- `ONS_APPROVED_CODE_SHA`: SHA exato do código aprovado, atualizar após cada revisão.
- `ONS_COLLECTOR_ENABLED`: habilita coleta.
- `ONS_PUBLIC_DATA_RELEASE_ENABLED`: habilita publicação de DADOS públicos somente.
- `ONS_ALLOW_BOOTSTRAP`: permitir apenas a primeira inicialização; depois desabilitar.

Não há gatilhos de pull request ou push. Não adicionar tokens a contribuições externas.
O mantenedor deve revisar mudanças de código antes de aprovar novo SHA.
Horários-alvo: 13h10, 17h10 e 21h10 de Brasília; GitHub pode atrasar/omitir execuções.
Após 60 dias sem atividade no repositório público, pode desabilitar agendamentos.
Não há garantia de serviço nem de preço futuro. Não se usa commit artificial para
contornar essa regra. Monitorar falhas/idade da base e reativar quando necessário.

Fontes oficiais de limites:
- https://docs.github.com/en/actions/concepts/billing-and-usage
- https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases
- https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows

## Integração privada opcional

O painel continua privado no Cloudflare. `sync_panel.py` envia um manifesto e os JSONs validados, um arquivo por vez. A chave `THERMAL_SYNC_KEY` fica em Secrets; `THERMAL_SYNC_URL` é uma variável de repositório. Nenhum valor aparece no código ou nos logs. Somente `ONS_PANEL_SYNC_ENABLED=true` ativa essa etapa.

O receptor mantém atual, recuperação e no máximo um candidato temporário. Só promove após verificar todos os arquivos. Falhas preservam a base anterior, e uma execução idêntica não envia novamente os arquivos. O processamento de CSV/Parquet continua no GitHub.

A chave restrita não permite alterar usuários, senhas, código, configurações de conta ou recursos Cloudflare. Não adicioná-la ao repositório nem a contribuições externas.
