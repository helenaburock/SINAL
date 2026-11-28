# Arquitetura do pipeline: relato do cidadão até a ação da prefeitura

> Status: rascunho da ideia, base para começar a implementação.

## Regra de ouro (o argumento anti-alucinação para o júri)

**O LLM interpreta e escreve. Os números vêm sempre das ferramentas.**

- Headway, atraso, comboio e previsão são calculados por código determinístico (GTFS, GPS, script oficial).
- Todo número no diagnóstico precisa apontar para o `tool_call_id` que o gerou. O Auditor reprova qualquer número sem origem.
- Quem decide se a falha é grave é uma regra explícita (limiares), não o LLM. Assim o HITL é previsível na demo.

---

## 1. Visão geral (4 camadas)

```mermaid
flowchart LR
    classDef citizen fill:#e1f5fe,stroke:#0277bd,color:#000
    classDef agent fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef data fill:#e8f5e9,stroke:#2e7d32,color:#000
    classDef operator fill:#fce4ec,stroke:#c2185b,color:#000

    subgraph C["Cidadão: simulador de WhatsApp (web)"]
        IN["Foto / Áudio / Texto"]:::citizen
        OUT["Resposta + previsão corrigida"]:::citizen
    end

    subgraph A["Camada agêntica (LangGraph)"]
        G["Grafo de agentes<br/>+ checkpointer"]:::agent
    end

    subgraph D["Dados oficiais do hackathon"]
        GTFS["GTFS planejado"]:::data
        GPS["GPS da frota"]:::data
        PRED["Modelo de previsão"]:::data
        EVAL["Script de medição oficial"]:::data
    end

    subgraph P["Dashboard COR / SMTR"]
        PANEL["Aba 1: Fila de decisões<br/>(HITL + histórico)"]:::operator
        MAP["Aba 2: Mapa ao vivo"]:::operator
        SMTR["Aba 3: Visão SMTR<br/>(ranking + insights)"]:::operator
    end

    DB[("Banco da solução<br/>relatos, diagnósticos,<br/>decisões, insights")]:::operator
    ANALISTA["Agente Analista<br/>(sob demanda / agendado)"]:::agent

    IN -->|POST /relatos| G
    G -.->|tools, só leitura| D
    G <-->|interrupt / resume| PANEL
    G -->|grava| DB
    G -->|mensagem final| OUT
    DB --> PANEL & MAP & SMTR
    GPS -.-> MAP
    ANALISTA -.->|lê| DB & D
    ANALISTA -->|insights| DB
```

---

## 1.1 Os agentes

São 6 agentes (nós com LLM). O resto do pipeline é código determinístico.

| # | Agente | Onde roda | O que faz |
|---|--------|-----------|-----------|
| 1 | **Triagem multimodal** | grafo do relato | áudio/foto/texto → relato estruturado; pede esclarecimento se faltar linha ou ponto |
| 2 | **Investigador** | grafo do relato | chama as tools de dados e monta o diagnóstico citando a origem de cada número |
| 3 | **Auditor** | grafo do relato | confere os números contra as tools e as tabelas de referência; devolve ao Investigador se reprovar |
| 4 | **Propositor de ação** | grafo do relato | em caso crítico, sugere a ação operacional para o operador aprovar |
| 5 | **Comunicador** | grafo do relato | resposta final ao cidadão com a previsão corrigida |
| 6 | **Analista** | grafo separado (dashboard) | encontra padrões recorrentes e escreve os insights da visão SMTR (ver seção 7) |

---

## 2. O grafo LangGraph (nós, arestas e decisões)

Versão refinada do fluxograma original. Acrescenta quatro coisas: pedido de esclarecimento ao cidadão, agrupamento de relatos repetidos, loop Auditor → Investigador e caminho de rejeição do operador.

```mermaid
flowchart TD
    classDef citizen fill:#e1f5fe,stroke:#0277bd,color:#000
    classDef agent fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef rule fill:#ede7f6,stroke:#5e35b1,color:#000
    classDef operator fill:#fce4ec,stroke:#c2185b,color:#000
    classDef data fill:#e8f5e9,stroke:#2e7d32,color:#000

    START(["Relato bruto chega<br/>texto + áudio + foto"]):::citizen

    TRIAGE["1. Agente Triagem multimodal<br/>STT do áudio, visão na foto<br/>→ linha, local, problema, urgência"]:::agent
    COMPLETE{"Relato completo?<br/>(linha e local identificados)"}:::rule
    ASK["Pedir esclarecimento<br/>'Qual linha? Em qual ponto?'"]:::citizen

    RESOLVE["2. Resolver entidades<br/>texto → route_id, stop_id, janela de tempo"]:::rule
    CLUSTER["3. Agrupar relatos<br/>mesma linha + trecho + ~30 min<br/>→ contador de cidadãos afetados"]:::rule

    INV["4. Agente Investigador<br/>(tool calling)"]:::agent
    T1[("get_planned_trips")]:::data
    T2[("get_vehicle_positions")]:::data
    T3[("get_predictions")]:::data
    T4[("run_official_metric")]:::data

    AUD["5. Agente Auditor<br/>confere números vs. saídas das tools<br/>e tabelas de referência"]:::agent
    AUDOK{"Diagnóstico<br/>aprovado?"}:::rule
    INCON["Marcar 'inconclusivo'<br/>após 2 tentativas"]:::rule

    SEV{"6. Roteador de severidade<br/>(regra determinística)"}:::rule

    PROPOSE["7. Propor ação<br/>ex.: segurar ônibus, despachar reserva,<br/>alerta para frota"]:::agent
    HITL[/"8. interrupt()<br/>Painel do operador: resumo técnico<br/>+ evidência do cidadão + ação proposta"/]:::operator
    DEC{"Decisão do operador"}:::operator
    LOG[("Log auditável<br/>quem, quando, o quê, por quê")]:::operator
    EXEC["9. Publicar registro operacional<br/>(e disparar o alerta simulado)"]:::agent

    COMM["10. Agente Comunicador<br/>resposta + previsão corrigida"]:::agent
    END(["Cidadão recebe no simulador"]):::citizen

    START --> TRIAGE --> COMPLETE
    COMPLETE -- Não --> ASK -->|cidadão responde| TRIAGE
    COMPLETE -- Sim --> RESOLVE --> CLUSTER --> INV

    INV -.-> T1 & T2 & T3 & T4
    INV --> AUD --> AUDOK
    AUDOK -- "Não (com motivo)" --> INV
    AUDOK -- "Não, 2ª vez" --> INCON --> COMM
    AUDOK -- Sim --> SEV

    SEV -- "Rotina<br/>(atraso leve, dentro do contrato)" --> COMM
    SEV -- "Crítico<br/>(comboio, buraco de headway, N relatos)" --> PROPOSE --> HITL --> DEC

    DEC -- Aprovar --> LOG
    DEC -- "Editar ação" --> LOG
    DEC -- Rejeitar --> LOG
    LOG -->|aprovado/editado| EXEC --> COMM
    LOG -->|rejeitado| COMM

    COMM --> END
```

### O que cada nó faz

| # | Nó | Tipo | Entrada → saída |
|---|----|------|-----------------|
| 1 | Triagem multimodal | LLM (visão + STT) | mensagem bruta → `RelatoEstruturado` (saída estruturada / JSON schema) |
| 2 | Resolver entidades | Código | "linha 474, ponto da Rio Branco" → `route_id`, `stop_id`, janela `[t-30min, t]` (busca fuzzy no GTFS) |
| 3 | Agrupar relatos | Código | junta relatos parecidos; 5 cidadãos reclamando do mesmo trecho pesam na severidade |
| 4 | Investigador | LLM + tools | decide quais tools chamar e monta o diagnóstico preliminar, citando a origem de cada número |
| 5 | Auditor | LLM + checagem em código | recalcula/confere cada número contra as tools e as tabelas de referência; reprova com motivo |
| 6 | Roteador de severidade | Código | métricas → `rotina` ou `critico` (limiares abaixo) |
| 7 | Propor ação | LLM | diagnóstico → ação operacional sugerida + justificativa |
| 8 | HITL | `interrupt()` do LangGraph | pausa o grafo e salva o estado no checkpointer |
| 9 | Executar | Código | grava o registro operacional e simula o alerta para a frota |
| 10 | Comunicador | LLM | escreve a resposta em linguagem simples, com a previsão corrigida vinda de `get_predictions` |

### Tools do Investigador

| Tool | Fonte | Retorna |
|------|-------|---------|
| `get_planned_trips(route_id, stop_id, janela)` | GTFS (`stop_times`, `trips`, `calendar`) | horários planejados, headway planejado |
| `get_vehicle_positions(route_id, janela)` | GPS | posições e horários de cada veículo da linha |
| `get_predictions(route_id, stop_id)` | modelo de previsão | próximas chegadas previstas |
| `run_official_metric(nome, params)` | script de medição oficial | headway real, pontualidade, comboio etc. |
| `get_reference_table(metrica)` | tabelas oficiais | limites contratuais (usado pelo Auditor) |

### Roteador de severidade (exemplo de regra; ajustar aos limites oficiais)

```text
CRITICO se qualquer um:
  - comboio: 2+ veículos da mesma linha a menos de X m / Y min um do outro
  - buraco de headway: headway real > 2 × headway planejado
  - relatos agrupados >= 3 no mesmo trecho em 30 min E métrica fora do contrato
ROTINA caso contrário
```

---

## 3. Sequência no tempo (o que o júri vê na demo)

```mermaid
sequenceDiagram
    autonumber
    actor Cid as Cidadão (simulador)
    participant API as Backend (FastAPI)
    participant G as Grafo LangGraph
    participant T as Tools (GTFS/GPS/Previsão/Script)
    actor Op as Operador (painel)

    Cid->>API: áudio "o 474 não passa há 40 min" + foto do ponto
    API->>G: invoke(thread_id = id do relato)
    G->>G: Triagem → linha 474, ponto X, urgência alta
    G->>T: get_planned_trips / get_vehicle_positions / run_official_metric
    T-->>G: headway planejado 10 min, real 38 min, 3 ônibus em comboio
    G->>G: Auditor confere → OK
    G->>G: Severidade = CRÍTICO → propõe "despachar reserva"
    G-->>API: interrupt(payload com resumo + evidência)
    API-->>Op: card novo no painel (WebSocket/SSE)
    API-->>Cid: "Recebemos, estamos verificando com a central"
    Op->>API: Aprovar (ou editar / rejeitar) + comentário
    API->>G: Command(resume = decisão)
    G->>G: grava log + registro operacional
    G->>T: get_predictions (atualizada)
    G-->>API: mensagem final
    API-->>Cid: "Confirmado atraso. Ônibus extra liberado, chega em ~7 min"
```

---

## 4. Estado do grafo (o que passa entre os nós)

```python
class EstadoRelato(TypedDict):
    # entrada
    relato_id: str
    mensagem_bruta: dict            # texto, url_audio, url_foto, timestamp, geo
    # triagem
    relato: RelatoEstruturado       # linha, local, problema, urgencia, confianca
    route_id: str | None
    stop_id: str | None
    janela: tuple[datetime, datetime]
    cluster_id: str
    n_relatos_cluster: int
    # investigação
    evidencias: list[Evidencia]     # {tool, args, resultado, tool_call_id}
    diagnostico: Diagnostico        # texto + métricas, cada uma com tool_call_id
    tentativas_auditoria: int
    parecer_auditor: str
    # decisão
    severidade: Literal["rotina", "critico", "inconclusivo"]
    acao_proposta: Acao | None
    decisao_operador: Decisao | None   # aprovar/editar/rejeitar, quem, quando, comentario
    # saída
    resposta_cidadao: str
```

---

## 5. Como o HITL funciona no LangGraph

1. Compilar o grafo com checkpointer: `graph.compile(checkpointer=SqliteSaver(...))`.
2. No nó HITL, chamar `decisao = interrupt({"resumo": ..., "evidencia": ..., "acao": ...})`. O grafo para e o estado fica salvo pelo `thread_id`.
3. O backend lista os threads pausados; é isso que o painel do operador mostra.
4. Quando o operador clica, o backend chama `graph.invoke(Command(resume=decisao), config={"configurable": {"thread_id": ...}})` e o grafo continua do ponto onde parou.
5. Log auditável: tabela append-only `decisoes(relato_id, operador, acao_proposta, acao_final, decisao, comentario, timestamp, hash_evidencias)`.

Extras que valem pontos:
- **Timeout:** se o operador não responder em N minutos, escalar ou mandar ao cidadão uma resposta provisória.
- **Diferença proposta × final:** o log mostra o que a IA sugeriu e o que o humano decidiu. É uma métrica de confiança.

---

## 6. Stack sugerida (mínima para hackathon)

| Parte | Escolha |
|-------|---------|
| Backend | FastAPI + LangGraph + SQLite (checkpointer, log e tabelas do dashboard) |
| LLM multimodal | modelo com visão + saída estruturada; STT para o áudio |
| Dados | pandas/duckdb sobre os arquivos GTFS/GPS do hackathon |
| Front | uma app web com duas áreas: simulador de WhatsApp e dashboard COR/SMTR (3 abas), atualizadas por SSE/WebSocket |
| Mapa | Leaflet ou MapLibre com tiles OpenStreetMap; shapes das linhas vindos do `shapes.txt` do GTFS |
| Demo | 2 ou 3 cenários pré-gravados (rotina, comboio crítico, relato incompleto), para o fluxo não depender de sorte |

---

## 7. Dashboard de decisão (COR e SMTR)

O painel do operador vira um dashboard. Em vez de só aprovar casos um a um, a prefeitura passa a ver a rede inteira e a cruzar duas fontes que hoje ficam separadas:

- **o sinal do cidadão** (o que as pessoas estão sentindo no ponto), e
- **o sinal oficial** (o que GPS, GTFS e o script de medição dizem).

Mensagem para o júri: **o cidadão vira um sensor da rede.**

| Cidadão reclama? | Dados oficiais mostram falha? | Leitura |
|------------------|-------------------------------|---------|
| Sim | Sim | problema confirmado, prioridade alta |
| Sim | Não | possível falha de GPS, ônibus fora da rota ou problema que a métrica não captura: vale investigar |
| Não | Sim | falha silenciosa: a prefeitura age antes da reclamação |
| Não | Não | normal |

### 7.1 Dois públicos

| | COR: operação em tempo real | SMTR: regulação e planejamento |
|---|---|---|
| Pergunta | "O que está quebrando agora?" | "Onde o contrato é descumprido de forma recorrente?" |
| Horizonte | minutos | dias e semanas |
| Ação | aprovar/ajustar a ação agora | gerar evidência para fiscalização e ajustar a grade |
| Abas | 1 e 2 | 3 |

### 7.2 As três abas (em ordem de prioridade)

```mermaid
flowchart LR
    classDef must fill:#fce4ec,stroke:#c2185b,color:#000
    classDef should fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef nice fill:#e8f5e9,stroke:#2e7d32,color:#000

    A1["Aba 1: Fila de decisões<br/>OBRIGATÓRIA"]:::must
    A2["Aba 2: Mapa ao vivo<br/>IMPACTO NA DEMO"]:::should
    A3["Aba 3: Visão SMTR<br/>pode usar dados pré-calculados"]:::nice
    A1 --> A2 --> A3
```

**Aba 1: Fila de decisões (HITL + histórico)**
- Cards dos threads pausados no `interrupt()`, ordenados por severidade e por número de relatos agrupados.
- Cada card mostra: resumo técnico, métricas com origem (tool + valores), evidência do cidadão (foto, transcrição do áudio), ação proposta e parecer do Auditor.
- Botões: **Aprovar**, **Editar ação**, **Rejeitar** (comentário obrigatório ao editar ou rejeitar).
- Sub-aba **Histórico**: o log auditável, com o filtro "IA propôs X, humano decidiu Y".
- Indicadores no topo: casos pendentes, tempo médio até a decisão, taxa de aprovação sem edição.

**Aba 2: Mapa ao vivo**
- Traçado da linha (GTFS `shapes.txt`) e paradas.
- Posição dos ônibus (GPS), com destaque para veículos em comboio e trechos com buraco de headway.
- Pinos dos relatos dos cidadãos (cor = urgência; tamanho = quantidade de relatos agrupados).
- Clicar num pino ou num alerta abre o card correspondente da Aba 1.
- Filtro por linha e por janela de tempo (com o "relógio simulado", se os dados forem históricos).

**Aba 3: Visão SMTR (ranking + insights)**
- Ranking de linhas por: % de viagens fora do contrato (script oficial) × número de relatos.
- Heatmap linha × faixa horária × dia da semana.
- Visão por operadora/consórcio, se o GTFS trouxer `agency`.
- Cards de insight escritos pelo **Agente Analista**, cada um com botão "ver evidência".

### 7.3 Agente Analista (6º agente)

Roda num grafo separado do relato: sob demanda (botão "gerar análise") ou agendado (ex.: fim do dia). Não pausa nada e não toma ação; só gera texto para a Aba 3.

```mermaid
flowchart LR
    classDef agent fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef data fill:#e8f5e9,stroke:#2e7d32,color:#000
    classDef rule fill:#ede7f6,stroke:#5e35b1,color:#000

    Q["Pergunta ou agendamento<br/>ex.: 'linhas críticas da semana'"]:::rule
    AN["Agente Analista<br/>(tool calling)"]:::agent
    T1[("query_relatos_agregados")]:::data
    T2[("run_official_metric<br/>janela histórica")]:::data
    T3[("get_reference_table")]:::data
    CHK{"Checagem: todo número<br/>tem tool_call_id?"}:::rule
    OUT["Insight salvo no banco<br/>→ Aba 3"]:::rule

    Q --> AN
    AN -.-> T1 & T2 & T3
    AN --> CHK
    CHK -- Sim --> OUT
    CHK -- Não --> AN
```

Exemplo de insight:

> A linha 474 teve buraco de headway entre 7h e 8h em 4 dos últimos 5 dias úteis (headway real médio de 31 min contra 10 min planejados), com 23 relatos de cidadãos no mesmo período. Sugestão: revisar a grade da manhã com a operadora.

Mesma regra de ouro: os números vêm de `run_official_metric` e `query_relatos_agregados`; o LLM só redige e sugere. A checagem de origem é código, como no Auditor.

### 7.4 De onde vem cada dado

| Elemento do dashboard | Fonte | Quem grava |
|-----------------------|-------|------------|
| Cards pendentes | checkpointer do LangGraph (threads em `interrupt`) | grafo do relato |
| Histórico de decisões | tabela `decisoes` | nó HITL |
| Pinos de relatos | tabela `relatos` (+ `cluster_id`) | Triagem + Agrupar |
| Posição dos ônibus | GPS (direto, ou via `get_vehicle_positions`) | dados oficiais |
| Alertas de comboio/buraco | tabela `diagnosticos` | Investigador + Auditor |
| Ranking e heatmap | script oficial sobre janela histórica + `relatos` | job agregador |
| Cards de insight | tabela `insights` | Agente Analista |

### 7.5 Endpoints do backend para o dashboard

| Método | Rota | Uso |
|--------|------|-----|
| GET | `/dashboard/pendentes` | cards da Aba 1 |
| POST | `/dashboard/decisao/{relato_id}` | aprovar/editar/rejeitar → `Command(resume=...)` |
| GET | `/dashboard/historico` | log auditável |
| GET | `/dashboard/mapa?linha=&inicio=&fim=` | veículos, relatos e alertas |
| GET | `/dashboard/ranking?periodo=` | Aba 3 |
| POST | `/dashboard/insights/gerar` | dispara o Agente Analista |
| GET | `/dashboard/stream` | SSE: novos casos, novas decisões, posições |

### 7.6 Cuidado com o escopo

O dashboard não pode virar um segundo produto e roubar tempo do fluxo principal. Ordem de corte se o tempo apertar:

1. Aba 3 com dados pré-calculados e 2 ou 3 insights gerados antes da apresentação.
2. Mapa só com a linha do cenário da demo.
3. A Aba 1 nunca sai: é o HITL.

---

## 8. Perguntas em aberto

- [ ] Qual o formato exato dos dados do hackathon (GTFS estático? GPS em CSV ou API? janela de datas)?
- [ ] O script de medição oficial roda como função Python ou CLI? Quais métricas ele devolve?
- [ ] Os dados são históricos? Se sim, a demo precisa de um "relógio simulado" para que "agora" caia numa janela com dados.
- [ ] Quais limiares oficiais definem comboio e descumprimento de contrato?
- [ ] Qual o catálogo de ações que o operador pode aprovar?
- [ ] O GTFS traz `shapes.txt` e `agency` (operadora/consórcio)? Isso define o mapa e a visão por operadora.
- [ ] Quanto histórico de GPS temos? Define se o ranking e o heatmap da Aba 3 são viáveis com dados reais.
- [ ] Confirmar com quem conhece a operação o que COR e SMTR de fato precisam ver (as divisões da seção 7.1 são hipótese).
