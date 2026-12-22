# LegendasPT

> Procura legendas em português para os filmes e séries de uma pasta, escolhe a que melhor encaixa em cada vídeo e acerta-lhe os tempos, com PT-PT primeiro e PT-BR como recurso.

**English summary:** LegendasPT is a single-file Python tool with a small Tkinter window that finds Portuguese subtitles for every video in a folder. It tests candidates from free sources one by one, verifies from the text whether each is European or Brazilian Portuguese, and re-times it against a reference (an existing subtitle, an embedded track or the audio itself) using FFT cross-correlation and dynamic programming. It keeps the first candidate that reaches a minimum sync score and reports the result per video.

## Porquê

O ponto de partida foi uma TV Sony KDL-40WD650 a reproduzir filmes e séries por USB, com o leitor interno. As legendas têm de estar em português de Portugal e num ficheiro que o leitor aceite.

Arranjar essas legendas à mão mostrou sempre os mesmos problemas:

- A legenda PT-PT que existe foi feita para outra versão do vídeo: outro número de imagens por segundo (23,976 contra 25), um genérico ou um resumo inicial com outra duração, um corte a meio.
- Muitas legendas marcadas como "português" nos sites são português do Brasil, e o contrário também acontece.
- Para vários títulos não existe PT-PT em lado nenhum, e a única saída é PT-BR.
- As legendas trazem publicidade e linhas de crédito no início e no fim.
- Os sites têm limites diários de descarregamentos.

Em novembro de 2026 isto foi resolvido à mão para duas séries, numa sessão de trabalho: procurar, descarregar, comparar tempos com a legenda inglesa que vinha com os ficheiros, medir o desvio, limpar. Em dezembro passou a ser uma ferramenta com janela, para repetir o processo em qualquer pasta.

## O que faz

- Percorre uma ou várias pastas (com subpastas) e identifica cada vídeo pelo nome do ficheiro: título, temporada e episódio, ou ano.
- Reúne candidatas de várias fontes gratuitas e também as legendas portuguesas que já vieram com o vídeo.
- Testa as candidatas PT-PT da mais provável para a menos provável até uma atingir o sincronismo mínimo. Se nenhuma atingir, faz o mesmo com as PT-BR. Se nenhuma das duas atingir, grava a melhor que houver e marca-a como fraca no relatório.
- Confirma o idioma pelo próprio texto (PT-PT ou PT-BR), porque as etiquetas dos sites falham, e rejeita legendas que afinal estão em inglês ou sem marcas de português.
- Acerta os tempos da legenda ao vídeo: desvio, diferença de imagens por segundo e, quando a referência é uma legenda, cortes a meio.
- Remove publicidade e linhas de crédito no início e no fim.
- Grava `<nome do vídeo>.pt-PT.srt` (ou `.pt-BR.srt`) ao lado do vídeo, em UTF-8.
- Guarda numa subpasta a melhor alternativa do outro idioma, com a nota de sincronismo no nome do ficheiro, para comparar no leitor.
- Volta a procurar PT-PT para vídeos que só têm PT-BR.
- Guarda em cache tudo o que descarrega: repetir uma pasta não gasta a quota diária dos sites.
- Deixa em cada pasta um `LegendasPT_relatorio.txt` com o resultado de cada vídeo e um registo detalhado da última execução.
- Funciona com janela ou sem janela (para automatizar).

## Como funciona

```mermaid
flowchart TD
    A["Pasta de vídeos"] --> B["Identificar título, temporada,<br>episódio ou ano pelo nome"]
    B --> C["Reunir candidatas:<br>legendas PT junto do vídeo e fontes online"]
    B --> D["Escolher a referência de tempo:<br>legenda externa, legenda embutida ou áudio"]
    C --> E{"Próxima candidata,<br>por ordem de probabilidade"}
    D --> E
    E --> F["Limpar, confirmar o idioma pelo texto,<br>alinhar à referência, medir o sincronismo"]
    F -->|atinge o mínimo| G["Gravar .pt-PT.srt ou .pt-BR.srt"]
    F -->|não atinge| E
    E -->|esgotadas| H["Gravar a melhor e marcar FRACO"]
```

### Fontes

| Fonte | Conta | Notas |
|---|---|---|
| Legendas junto do vídeo (ao lado ou em `Subs`, `Subtitles`, `Legendas`) | não | as portuguesas são testadas primeiro, sem descarregar nada |
| OpenSubtitles.org (API antiga) | não | pesquisa pela impressão digital do ficheiro, pelo identificador da série ou pelo título; tem limite diário de descarregamentos |
| Gestdown (espelho público do Addic7ed) | não | só séries |
| OpenSubtitles.com (API atual) | opcional | chave de API gratuita e, opcionalmente, utilizador e palavra-passe; quando existe chave, é a primeira fonte consultada |
| SubDL | opcional | chave de API gratuita |

Para séries, o identificador usado na pesquisa vem da API pública do TVmaze.

### Ordenar as candidatas

Antes de descarregar, cada candidata recebe uma pontuação: semelhança entre o nome do ficheiro de vídeo e a versão para que a legenda foi feita (mesma família de origem, mesmo grupo, palavras em comum), bónus forte quando a fonte diz que a impressão digital do ficheiro coincide, pequeno bónus por número de descarregamentos e por autor de confiança, e penalização para legendas assinaladas como más ou como tradução automática. Legendas iguais com nomes diferentes só são testadas uma vez.

### Confirmar o idioma

O texto é comparado com duas listas de marcas: construções e vocabulário típicos de Portugal ("estás", "estou a fazer", "telemóvel", "autocarro") e do Brasil ("você", "estou fazendo", "celular", "ônibus"). Se uma das contagens for claramente maior, é essa a etiqueta que vale, mesmo que o site diga outra coisa.

### Referência de tempo

Por esta ordem:

1. Uma legenda que já esteja junto do vídeo, de preferência a inglesa. São ignoradas as portuguesas, as forçadas (só com as falas noutra língua) e as que não cobrem o vídeo todo.
2. Uma legenda de texto embutida no vídeo, extraída com o ffmpeg.
3. O áudio: o ffmpeg converte-o para mono a 8 kHz e um detetor simples de fala (energia na banda da voz, com limiar adaptado a janelas de 4 segundos para lidar com música de fundo) dá os instantes de início e fim de fala.

### Alinhamento

Tanto a candidata como a referência são transformadas em sinais com impulsos nos inícios e nos fins de cada fala, a 100 amostras por segundo.

1. **Desvio global e imagens por segundo.** Para cada relação de velocidade plausível (igual, 25 contra 23,976, 25 contra 24, 24 contra 23,976 e inversas) calcula-se a correlação cruzada por FFT e o desvio que a maximiza, até 15 minutos para cada lado. Uma relação diferente de 1 só ganha com margem clara, para evitar falsos positivos.
2. **Troços (só com legenda de referência).** Programação dinâmica sobre desvios possíveis, com um custo por mudar de desvio: o resultado é um desvio constante por troço, o que resolve intervalos e resumos iniciais de duração diferente.
3. **Verificação local.** Janelas de cerca de 30 falas com tolerância larga corrigem troços que ficaram desviados, mas só quando pelo menos duas janelas seguidas concordam.

Com o áudio como referência aplica-se só o passo 1: nos testes, dividir em troços com base no áudio criava cortes que não existiam.

### Medir o sincronismo

- **Com legenda de referência:** percentagem de falas cujo início coincide, com 0,4 segundos de tolerância, com um início de fala da referência.
- **Com áudio:** relação entre o pico da correlação e a mediana.

O nível de exigência define o que conta como "bom":

| Exigência | Legenda de referência | Áudio |
|---|---|---|
| Rigorosa | 62 % | 1,45 |
| Normal | 55 % | 1,35 |
| Tolerante | 48 % | 1,25 |

Duas salvaguardas com áudio: se a confiança for baixa, a legenda fica com o tempo original; se a legenda foi feita para a mesma versão do vídeo e o desvio medido é inferior a um segundo, também.

## Hardware e requisitos

- Feito e usado num PC com Windows 11.
- Destino das legendas: TV Sony KDL-40WD650 (leitor interno, por USB).
- Python 3.7 ou superior com Tkinter.
- `numpy` (se faltar, o programa tenta instalá-lo sozinho com o pip na primeira execução).
- `ffmpeg` e `ffprobe` no PATH, ou numa pasta `bin` ao lado do script. Sem eles só funciona a referência por legenda externa.
- Opcional: `chardet`, para adivinhar a codificação de legendas antigas (sem ele assume Windows-1252).

## Instalação

```bat
git clone https://github.com/stonedgelight/legendas-pt.git
cd legendas-pt
pip install numpy
```

Não há mais nada a instalar. Para usar as fontes opcionais, copiar `definicoes.exemplo.json` para `definicoes.json` e preencher as chaves, ou preenchê-las na janela, em "Definições…".

## Utilização

### Com janela

1. Duplo clique em `LegendasPT.bat` (ou `python legendas_pt.py`).
2. "Adicionar pasta…" para cada pasta de vídeos. Podem juntar-se várias.
3. Escolher as opções e carregar em "Procurar e sincronizar legendas".

O progresso aparece na janela. "Abrir registo" mostra o registo detalhado da última execução.

Opções:

| Opção | Omissão | Efeito |
|---|---|---|
| Idioma | PT-PT primeiro | "PT-PT primeiro; PT-BR só se nenhuma PT-PT sincronizar bem", "Comparar PT-PT e PT-BR e ficar com o melhor sincronismo" (PT-PT ganha os empates), "Só PT-PT", "Só PT-BR" |
| Exigência de sincronismo | Normal | Rigorosa, Normal ou Tolerante |
| Máx. candidatas a testar por idioma | 15 | cada candidata nova é um descarregamento; as repetidas vêm da cache |
| Guardar a melhor alternativa do outro idioma | ligado | fica em `LegendasPT_alternativas`, por exemplo `filme.pt-PT.sinc-48pc.srt` |
| Vídeos que só têm PT-BR: voltar a procurar PT-PT | ligado | se aparecer uma PT-PT com o mínimo, passa a ser a principal e a antiga fica como `.pt-BR.antiga.srt.txt` |
| Substituir legendas PT já existentes | desligado | por omissão, vídeos que já têm `.pt-PT.srt` ou `.pt-BR.srt` são saltados |
| Sincronizar | ligado | desligar só para ficar com a legenda tal como vem do site |
| Incluir subpastas | ligado | |

### Sem janela

```bat
python legendas_pt.py --auto "D:\Series\Uma Serie" "D:\Filmes" ^
    [--substituir] [--modo ptpt_primeiro|melhor|so_ptpt|so_ptbr] ^
    [--exigencia rigorosa|normal|tolerante] [--max 15]
```

`--auto-gui` seguido de pastas abre a janela com essas pastas e começa sozinho.

### O que fica em cada pasta

```
Pasta\
  Episodio.S01E01.mkv
  Episodio.S01E01.pt-PT.srt            a legenda escolhida, já sincronizada
  LegendasPT_relatorio.txt             uma linha por vídeo: estado, fonte, desvio, coincidência
  LegendasPT_alternativas\
    Episodio.S01E01.pt-BR.sinc-71pc.srt
```

## Estrutura do repositório

```
legendas-pt/
├── legendas_pt.py            tudo: fontes, alinhamento, motor e janela (cerca de 1630 linhas)
├── LegendasPT.bat            arranque por duplo clique em Windows
├── definicoes.exemplo.json   modelo das definições, sem chaves
├── README.md
├── LICENSE
├── .gitattributes            fins de linha por tipo de ficheiro
└── .gitignore                definicoes.json, ultimo_registo.txt, cache/, legendas e relatórios
```

## Objetivos e decisões

**Requisitos que guiaram o desenho**, todos visíveis no código:

- Um script universal com janela, para processar pastas inteiras.
- Regra de escolha: testar as PT-PT até uma ter o sincronismo mínimo; se nenhuma, passar às PT-BR com o mesmo método e identificar o idioma no nome do ficheiro.
- As escolhas (forçar idioma, comparar os dois) controláveis pela janela.
- Só fontes gratuitas.

**Da versão 1.0 para a 1.1** (dezembro de 2026). A 1.0 avisava quando o sincronismo PT-PT era fraco, mas não ia buscar uma PT-BR melhor nem deixava comparar, e de cada vídeo só testava três candidatas.

| | 1.0 | 1.1 |
|---|---|---|
| Candidatas testadas por vídeo | 3, com PT-PT à frente | até 15 por idioma (configurável), sem repetir legendas iguais |
| Idioma | aceitar ou não PT-BR | quatro modos, incluindo comparar os dois |
| Critério de paragem | primeira PT-PT com 75 % de sobreposição | primeira do idioma que atinja o mínimo do nível de exigência; senão a melhor, marcada FRACO |
| Medida de sincronismo | sobreposição dos intervalos em que há legenda no ecrã | coincidência de inícios de fala (0,4 s) e impulsos em inícios e fins |
| Troços | desvios até 20 s em torno do global | desvios até 75 s, custo de mudança maior e verificação local por janelas |
| Áudio como referência | limiar global; divisão em troços | limiar adaptativo local; só desvio global e fps |
| Escolha da referência | a primeira legenda com mais de 20 linhas | ignora forçadas e as que não cobrem o vídeo |
| Legendas PT já na pasta | ignoradas | testadas primeiro |
| Descarregamentos | sempre novos | cache em disco |
| Extras | | alternativas do outro idioma, repescagem de PT-PT, relatório com contagens |

**Outras decisões:**

- **Referência por legenda antes do áudio.** Uma legenda dá instantes exatos por fala e permite detetar cortes; o áudio só serve para desvio global.
- **Inícios de fala em vez de sobreposição.** Na análise manual de novembro, a medida de sobreposição saturava quando a legenda de referência era densa, e a contagem simples de inícios era ruidosa porque duas línguas dividem as falas de forma diferente. A versão 1.1 combina correlação de impulsos (para encontrar o desvio) com a taxa de coincidência (para decidir se é bom).
- **Penalizar muitos troços.** Um alinhamento com muitos troços costuma ser um encaixe forçado: cada troço extra desconta um ponto percentual na escolha.
- **Não apagar nada.** A legenda substituída fica com outro nome, fora do alcance do leitor mas recuperável.
- **Cache antes de tudo.** As fontes gratuitas têm quotas diárias. Com a cache, mudar as opções e repetir uma pasta não gasta descarregamentos.

## Estado e limitações

Versão 1.1, em uso pelo autor.

- Na última execução registada (20 episódios em duas pastas, exigência rigorosa) gravou 20 legendas: 19 com sincronismo "bom" e 1 "razoável". Em 19 casos a referência foi a legenda embutida no vídeo e num caso o áudio. É um registo de uso, não uma avaliação sistemática.
- Com o áudio como referência corrige desvio e fps, mas não cortes a meio.
- Com legenda de referência, uma diferença de poucos segundos num troço curto pode escapar.
- Foi feito para filmes e séries com nomes convencionais. Apontado a uma pasta com um vídeo pessoal curto, descarregou e gravou uma legenda sem relação: com vídeos muito curtos a medida de confiança do áudio dispara e não há verificação de que a duração da legenda corresponde à do vídeo.
- A deteção PT-PT ou PT-BR é uma heurística por listas de palavras. Quando o texto não é conclusivo, vale a etiqueta do site.
- A API antiga do OpenSubtitles.org é usada sem conta e com um identificador genérico de cliente (`TemporaryUserAgent`, no atributo `H` da classe `OpenSubtitlesOrg`); tem limite diário e pode deixar de responder a qualquer momento. Quem a usar com regularidade deve registar um identificador próprio junto do serviço e pô-lo nesse atributo. Quando recusa, basta repetir no dia seguinte: os vídeos já tratados são saltados.
- A legenda é gravada com o sufixo de idioma (`.pt-PT.srt` ou `.pt-BR.srt`) e não há opção para a gravar com o nome exato do vídeo. Um leitor que só carregue legendas com o mesmo nome do vídeo obriga a mudar o nome do ficheiro à mão.
- Só foi usado em Windows. O motor não tem nada específico do Windows além do arranque por `.bat` e do botão "Abrir registo", mas noutros sistemas não foi testado.
- Não há testes automáticos no repositório.

## Uso responsável

- As legendas são trabalho de quem as traduziu, muitas vezes de forma voluntária. A ferramenta serve para as encontrar e ajustar para uso pessoal; não é para as redistribuir.
- Cada fonte tem os seus termos e as suas quotas. A cache existe para não pedir duas vezes a mesma coisa.
- A limpeza remove linhas de publicidade e de crédito do ficheiro gravado. O original, tal como veio da fonte, fica na cache.
- O repositório não inclui legendas nem qualquer conteúdo de terceiros.

## Segurança e privacidade

- **O que sai do computador:** o título, a temporada e o episódio de cada vídeo (ou o ano, nos filmes), o tamanho do ficheiro e uma impressão digital calculada sobre o início e o fim do ficheiro (o método habitual do OpenSubtitles) seguem para as fontes de legendas; o título das séries segue para o TVmaze.
- **Chaves e credenciais:** a chave de API, o utilizador e a palavra-passe do OpenSubtitles.com e a chave do SubDL ficam em texto simples em `definicoes.json`, ao lado do script. Esse ficheiro está no `.gitignore` e nunca deve ser partilhado.
- **O que é escrito no disco:** legendas, relatório e pasta de alternativas ao lado dos vídeos; cache, definições e registo da última execução ao lado do script. Os vídeos nunca são alterados.
- **Instalação automática:** se o `numpy` faltar, o script chama o pip para o instalar na conta do utilizador.
- **Fora do repositório, de propósito:** definições com credenciais, registo de execução (tem caminhos e títulos) e a cache de legendas descarregadas.

## Como foi feito

Desenvolvido pelo autor em sessões de trabalho com o Claude (Claude Code e claude.ai), a partir de um caso resolvido à mão, e afinado com filmes e séries reais.

## Licença

MIT. Dependências de terceiros (numpy, ffmpeg) mantêm as suas licenças. As fontes de legendas mantêm os seus termos de uso.

---
André Carmo · andrecarmo.pt
