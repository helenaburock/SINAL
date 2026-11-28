# Arquitetura do sistema: relato do cidadão até a ação da prefeitura

> Status: rascunho da arquitetura, base para começar a implementação. Nada foi construído ainda.
>
> Base: o desenho de serviços do time (REST Open API, WS API, fila de prompts, Worker com agente, Redis, Postgres e orquestrador de dados abertos), adaptado às decisões abaixo.

## Decisões de stack

| Tema | Decisão |
|------|---------|
| Linguagem | **Python em todos os serviços de backend** (APIs, Worker, ingestão) |
| Front | **Next.js + shadcn/ui** (dashboard COR/SMTR e simulador de WhatsApp de backup) |
| Agentes | **LangGraph** (rodando no Worker) |
| LLM | Gemini (do desenho original), via Vertex AI na GCP |
| Canal do cidadão | **WhatsApp real via [WAHA](https://waha.devlike.pro)** (WhatsApp HTTP API, self-hosted) |
| Ingestão de dados | **Cloud Composer** (Airflow) **ou Cloud Run functions** para os scripts de injeção |
| Deploy | **GCP, em uma VM** (Compute Engine) |

## Regra de ouro (o argumento anti-alucinação para o júri)

**O LLM interpreta e escreve. Os números vêm sempre das ferramentas.**

- Headway, atraso, comboio e previsão são calculados por código determinístico (GTFS, GPS, script oficial) e ficam no Postgres.
- Todo número no diagnóstico precisa apontar para o `tool_call_id` que o gerou. O Auditor reprova qualquer número sem origem.
- Quem decide se a falha é grave é uma regra explícita (limiares), não o LLM. Assim o HITL é previsível na demo.

---

## 1. Arquitetura de serviços

```mermaid
flowchart LR
    classDef citizen fill:#e1f5fe,stroke:#0277bd,color:#000
    classDef svc fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef store fill:#ede7f6,stroke:#5e35b1,color:#000
    classDef data fill:#e8f5e9,stroke:#2e7d32,color:#000
    classDef operator fill:#fce4ec,stroke:#c2185b,color:#000

    ZAP["Cidadão no WhatsApp"]:::citizen

    subgraph VM["VM na GCP (docker compose)"]
        WAHA["WAHA<br/>gateway WhatsApp"]:::svc

        subgraph REST["REST Open API (FastAPI)"]
            CRUD["CRUD denúncia<br/>+ webhook WAHA"]:::svc
            QEV["Query advents street<br/>(eventos na via)"]:::svc
            DEC["Decisões HITL<br/>+ rotas do dashboard"]:::svc
        end

        subgraph WS["WS API: agente / realtime (FastAPI WebSocket)"]
            BUSC["Bus checker"]:::svc
            ADVC["Advents checker"]:::svc
            CONN["Agente handle connections"]:::svc
            BUSAPI["BUS api"]:::svc
        end

        QUEUE[["Fila de prompts<br/>(Procrastinate, sobre o Postgres)"]]:::store
        REDIS[("Redis<br/>cache + pub/sub")]:::store
        PG[("Postgres + PostGIS<br/>long term data<br/>+ checkpointer LangGraph")]:::store

        subgraph WORKER["Worker (LangGraph)"]
            AG["Grafo de agentes"]:::svc
            TDOC["Tool: Document Reader"]:::svc
            TSQL["Tool: SQL executer<br/>(somente leitura)"]:::svc
            LLM["LLM Gemini"]:::svc
        end

        DASH["Dashboard COR / SMTR<br/>(Next.js + shadcn/ui)"]:::operator
    end

    subgraph ORQ["Orquestrador (fora da VM)"]
        OPEN["Dados abertos<br/>ônibus, trajetos, adversidades da via, GTFS"]:::data
        PIPE["Pipeline async<br/>Composer ou Cloud Run functions"]:::data
    end

    ZAP <--> WAHA
    WAHA -->|webhook 'message'| CRUD
    CRUD --> PG
    CRUD -->|enfileira| QUEUE
    QUEUE --> AG
    AG --> TDOC & TSQL & LLM
    TSQL --> PG
    AG -->|estado, diagnósticos| PG
    AG -->|eventos| REDIS
    AG -->|sendText / sendImage| WAHA
    REDIS --> CONN
    BUSC & ADVC --> REDIS
    BUSAPI --> REDIS
    CONN <-->|WebSocket| DASH
    DASH -->|aprovar / editar / rejeitar| DEC
    DEC -->|enfileira resume| QUEUE
    QEV --> PG
    OPEN --> PIPE --> PG
```

### Do desenho original para a versão Python

| Componente no desenho | Como fica | Observação |
|-----------------------|-----------|------------|
| **REST Open API** | FastAPI | CRUD de denúncias, consulta de eventos na via, **webhook do WAHA**, rotas do dashboard e da decisão HITL |
| CRUD DENUNCIA | tabela `relatos` + rotas `/denuncias` | uma denúncia = um relato do cidadão; o `relato_id` vira o `thread_id` do LangGraph |
| Query advents street | rota `/eventos-via` | eventos na via (obras, acidentes, alagamentos) vindos dos dados abertos; também viram tool do Investigador |
| **WS API (agente / realtime)** | FastAPI com WebSocket | empurra para o dashboard o que acontece em tempo real |
| Bus checker | tarefa periódica | lê as posições mais recentes da BUS api e detecta comboio/buraco de headway; grava no Redis |
| Advents checker | tarefa periódica | verifica eventos novos na via perto das linhas monitoradas |
| Agente handle connections | gerenciador de WebSocket | assina o pub/sub do Redis e repassa ao dashboard: caso novo, etapa do grafo, decisão, posições |
| BUS api | cliente da API de GPS | fonte em tempo real das posições; o histórico vai ao Postgres pelo pipeline |
| **PGBoss fila de prompts** | **Procrastinate** | pg-boss é Node; Procrastinate é o equivalente em Python, também usa o Postgres como fila (sem serviço extra). Alternativa: arq/RQ sobre o Redis que já existe |
| **Redis (cache)** | Redis | cache das últimas posições + **pub/sub** entre Worker e WS API |
| **Postgres (long term data)** | Postgres com **PostGIS** | dados oficiais, relatos, diagnósticos, decisões, insights e o checkpointer do LangGraph. PostGIS ajuda em "ônibus a menos de X m" e "ponto mais próximo" |
| **Worker / Agente de IA** | processo Python consumindo a fila e rodando o grafo LangGraph | pode ter várias réplicas |
| Tool: Document Reader | tool LangChain | lê documentos oficiais: contrato, tabelas de referência, documentação do script de medição (usada pelo Auditor e pelo Analista) |
| Tool: SQL executer | tool LangChain com proteção (ver 2.2) | consulta os dados no Postgres |
| LLM gemini | `langchain-google-vertexai` | Gemini é multimodal: entende **áudio e imagem** direto, sem STT separado |
| **Orquestrador** | Composer ou Cloud Run functions (ver seção 6) | scripts de injeção dos dados abertos no Postgres |

---

## 1.1 Os agentes

São 6 agentes (nós com LLM), todos rodando no **Worker**. O resto do pipeline é código determinístico.

| # | Agente | Onde roda | O que faz |
|---|--------|-----------|-----------|
| 1 | **Triagem multimodal** | grafo do relato | áudio/foto/texto do WhatsApp → relato estruturado; pede esclarecimento se faltar linha ou ponto |
| 2 | **Investigador** | grafo do relato | chama as tools de dados e monta o diagnóstico citando a origem de cada número |
| 3 | **Auditor** | grafo do relato | confere os números contra as tools e as tabelas de referência (Document Reader); devolve ao Investigador se reprovar |
| 4 | **Propositor de ação** | grafo do relato | em caso crítico, sugere a ação operacional para o operador aprovar |
| 5 | **Comunicador** | grafo do relato | resposta final ao cidadão pelo WhatsApp, com a previsão corrigida |
| 6 | **Analista** | grafo separado (dashboard) | encontra padrões recorrentes e escreve os insights da visão SMTR (ver seção 7) |

---

## 2. O grafo LangGraph (nós, arestas e decisões)

```mermaid
flowchart TD
    classDef citizen fill:#e1f5fe,stroke:#0277bd,color:#000
    classDef agent fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef rule fill:#ede7f6,stroke:#5e35b1,color:#000
    classDef operator fill:#fce4ec,stroke:#c2185b,color:#000
    classDef data fill:#e8f5e9,stroke:#2e7d32,color:#000

    START(["Relato chega pelo WhatsApp (WAHA)<br/>texto + áudio + foto"]):::citizen

    TRIAGE["1. Agente Triagem multimodal<br/>Gemini ouve o áudio e vê a foto<br/>→ linha, local, problema, urgência"]:::agent
    COMPLETE{"Relato completo?<br/>(linha e local identificados)"}:::rule
    ASK["Pedir esclarecimento no WhatsApp<br/>'Qual linha? Em qual ponto?'"]:::citizen

    RESOLVE["2. Resolver entidades<br/>texto → route_id, stop_id, janela de tempo"]:::rule
    CLUSTER["3. Agrupar relatos<br/>mesma linha + trecho + ~30 min<br/>→ contador de cidadãos afetados"]:::rule

    INV["4. Agente Investigador<br/>(tool calling)"]:::agent
    T1[("get_planned_trips")]:::data
    T2[("get_vehicle_positions")]:::data
    T3[("get_predictions")]:::data
    T4[("get_official_metrics")]:::data
    T5[("get_street_events")]:::data

    AUD["5. Agente Auditor<br/>confere números vs. saídas das tools<br/>e tabelas de referência"]:::agent
    AUDOK{"Diagnóstico<br/>aprovado?"}:::rule
    INCON["Marcar 'inconclusivo'<br/>após 2 tentativas"]:::rule

    SEV{"6. Roteador de severidade<br/>(regra determinística)"}:::rule

    PROPOSE["7. Propor ação<br/>ex.: segurar ônibus, despachar reserva,<br/>alerta para frota"]:::agent
    HITL[/"8. interrupt()<br/>Dashboard: resumo técnico<br/>+ evidência do cidadão + ação proposta"/]:::operator
    DEC{"Decisão do operador"}:::operator
    LOG[("Log auditável<br/>quem, quando, o quê, por quê")]:::operator
    EXEC["9. Publicar registro operacional<br/>(e disparar o alerta simulado)"]:::agent

    COMM["10. Agente Comunicador<br/>resposta + previsão corrigida"]:::agent
    END(["Cidadão recebe no WhatsApp"]):::citizen

    START --> TRIAGE --> COMPLETE
    COMPLETE -- Não --> ASK -->|cidadão responde| TRIAGE
    COMPLETE -- Sim --> RESOLVE --> CLUSTER --> INV

    INV -.-> T1 & T2 & T3 & T4 & T5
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

O pedido de esclarecimento também é um `interrupt()`: o grafo pausa esperando a próxima mensagem do mesmo `chatId` no WhatsApp, e o webhook retoma o thread em vez de abrir um relato novo.

### 2.1 O que cada nó faz

| # | Nó | Tipo | Entrada → saída |
|---|----|------|-----------------|
| 1 | Triagem multimodal | LLM (Gemini com áudio + imagem) | mensagem do WAHA → `RelatoEstruturado` (saída estruturada / JSON schema) |
| 2 | Resolver entidades | Código | "linha 474, ponto da Rio Branco" → `route_id`, `stop_id`, janela `[t-30min, t]` (busca fuzzy no GTFS + PostGIS se vier localização) |
| 3 | Agrupar relatos | Código | junta relatos parecidos; 5 cidadãos reclamando do mesmo trecho pesam na severidade |
| 4 | Investigador | LLM + tools | decide quais tools chamar e monta o diagnóstico preliminar, citando a origem de cada número |
| 5 | Auditor | LLM + checagem em código | confere cada número contra as tools e as tabelas de referência; reprova com motivo |
| 6 | Roteador de severidade | Código | métricas → `rotina` ou `critico` (limiares abaixo) |
| 7 | Propor ação | LLM | diagnóstico → ação operacional sugerida + justificativa |
| 8 | HITL | `interrupt()` do LangGraph | pausa o grafo e salva o estado no checkpointer do Postgres |
| 9 | Executar | Código | grava o registro operacional e simula o alerta para a frota |
| 10 | Comunicador | LLM | escreve a resposta e envia pelo WAHA (`sendText`), com a previsão corrigida vinda de `get_predictions` |

### 2.2 Tools do Worker

As tools do desenho original (**SQL executer** e **Document Reader**) viram a base das tools abaixo.

| Tool | Implementação | Retorna |
|------|---------------|---------|
| `get_planned_trips(route_id, stop_id, janela)` | SQL parametrizado sobre o GTFS no Postgres | horários planejados, headway planejado |
| `get_vehicle_positions(route_id, janela)` | Redis (últimos minutos) ou Postgres (histórico) | posições e horários de cada veículo da linha |
| `get_predictions(route_id, stop_id)` | modelo de previsão | próximas chegadas previstas |
| `get_official_metrics(route_id, janela)` | tabelas pré-calculadas pelo pipeline com o script oficial (ou execução sob demanda no Worker) | headway real, pontualidade, comboio etc. |
| `get_street_events(lat, lon, raio, janela)` | PostGIS sobre os eventos da via (o "advents street") | obras, acidentes, alagamentos perto do trecho: explicam a causa do atraso |
| `get_reference_table(metrica)` | **Document Reader** | limites contratuais (usado pelo Auditor) |
| `sql_query(sql)` | **SQL executer** com proteção | consultas livres, só para o Agente Analista |

Proteção do **SQL executer** (o LLM nunca escreve SQL com poder de alterar dados):
- usuário do Postgres **somente leitura**, com acesso só a um schema de views (`analytics`);
- `statement_timeout` curto e `LIMIT` obrigatório;
- os agentes do grafo do relato usam as tools parametrizadas; SQL livre fica só com o Analista.

### 2.3 Roteador de severidade (exemplo de regra; ajustar aos limites oficiais)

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
    actor Cid as Cidadão (WhatsApp)
    participant W as WAHA
    participant R as REST Open API
    participant Q as Fila (Procrastinate)
    participant K as Worker (LangGraph)
    participant PG as Postgres
    participant RD as Redis
    participant WS as WS API
    actor Op as Operador (dashboard)

    Cid->>W: áudio "o 474 não passa há 40 min" + foto do ponto
    W->>R: webhook "message" (chatId, mídia)
    R->>PG: grava denúncia (relato_id)
    R->>Q: enfileira job(relato_id)
    R-->>W: sendText "Recebemos, estamos verificando"
    W-->>Cid: "Recebemos, estamos verificando"
    Q->>K: job
    K->>K: Triagem (Gemini) → linha 474, ponto X, urgência alta
    K->>PG: tools: GTFS, métricas oficiais, eventos na via
    K->>RD: tool: posições recentes
    K->>K: Auditor OK → severidade CRÍTICO → propõe "despachar reserva"
    K->>PG: interrupt() salva estado no checkpointer
    K->>RD: publish "caso_pendente"
    RD->>WS: evento
    WS-->>Op: card novo no dashboard (WebSocket)
    Op->>R: POST decisão (aprovar / editar / rejeitar)
    R->>PG: grava no log auditável
    R->>Q: enfileira resume(relato_id, decisão)
    Q->>K: job
    K->>K: Command(resume=decisão) → executa → Comunicador
    K->>W: sendText (resposta + previsão corrigida)
    W-->>Cid: "Confirmado atraso. Ônibus extra liberado, chega em ~7 min"
    K->>RD: publish "caso_resolvido"
    RD->>WS: evento
    WS-->>Op: card sai da fila
```

---

## 4. Estado do grafo (o que passa entre os nós)

```python
class EstadoRelato(TypedDict):
    # entrada
    relato_id: str                  # também é o thread_id do LangGraph
    chat_id: str                    # chatId do WAHA, para responder ao cidadão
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

## 5. HITL e integração com o WhatsApp

### 5.1 HITL com fila

1. O grafo é compilado com o checkpointer do Postgres: `graph.compile(checkpointer=PostgresSaver(...))` (pacote `langgraph-checkpoint-postgres`).
2. No nó HITL, `decisao = interrupt({"resumo": ..., "evidencia": ..., "acao": ...})`. O grafo para, o estado fica salvo no Postgres pelo `thread_id` e o Worker fica livre para outros jobs.
3. O Worker publica `caso_pendente` no Redis; a WS API repassa ao dashboard.
4. O operador decide → REST grava no log e enfileira um job `resume`.
5. Qualquer réplica do Worker pega o job e chama `graph.invoke(Command(resume=decisao), config={"configurable": {"thread_id": relato_id}})`.
6. Log auditável: tabela append-only `decisoes(relato_id, operador, acao_proposta, acao_final, decisao, comentario, timestamp, hash_evidencias)`.

Extras que valem pontos:
- **Timeout:** se o operador não responder em N minutos, um job agendado escala o caso ou manda ao cidadão uma resposta provisória.
- **Diferença proposta × final:** o log mostra o que a IA sugeriu e o que o humano decidiu. É uma métrica de confiança.

### 5.2 WAHA

- Roda como container na VM (imagem `devlikeapro/waha`), com uma sessão pareada por QR code a um **número dedicado** do projeto.
- **Entrada:** o WAHA manda um webhook (evento `message`) para `POST /webhooks/waha` da REST API, com `chatId`, texto e, se houver, a mídia (áudio/foto).
- **Saída:** o Worker chama a API do WAHA (`sendText`, e opcionalmente `sendImage`) com o `chatId` guardado no estado.
- **Roteamento da conversa:** se o `chatId` tem um thread pausado esperando esclarecimento, o webhook enfileira um `resume`; senão, cria uma denúncia nova.
- O webhook trafega só dentro da rede do docker compose (WAHA → REST), sem exposição pública.
- O painel e a API do WAHA ficam fechados (API key do WAHA + sem porta pública).

Pontos de atenção:
- O WAHA usa uma API não oficial do WhatsApp; existe risco de bloqueio do número. Usar número dedicado, nunca pessoal.
- Confirmar na documentação qual versão (Core gratuita ou Plus) e qual engine baixam **mídia** (áudio e foto) no nosso cenário. Isso decide se a entrada multimodal funciona com a versão gratuita.
- **Plano B para a banca:** manter um simulador de WhatsApp como página do próprio front Next.js (`/simulador`), que chama o mesmo `POST /webhooks/waha` com o mesmo formato de payload, caso o WhatsApp falhe na hora.

---

## 6. Ingestão de dados (o "orquestrador")

Os scripts de injeção leem os dados abertos (GTFS, GPS da frota, trajetos, adversidades da via) e gravam no Postgres da VM. Também rodam o **script de medição oficial** periodicamente e salvam as métricas prontas, para o Worker só consultar.

| | Cloud Composer (Airflow gerenciado) | Cloud Run functions + Cloud Scheduler |
|---|---|---|
| O que é | DAGs Python com dependências, retries e backfill | uma função Python por script, disparada por agendamento |
| Bom para | pipelines com várias etapas encadeadas e reprocessamento histórico | jobs simples e independentes (baixar GTFS, puxar GPS, recalcular métricas) |
| Custo | alto mesmo parado (ambiente sempre ligado) | paga por execução, quase zero no hackathon |
| Tempo para subir | ~20-30 min para criar o ambiente | minutos |

**Recomendação para o hackathon:** Cloud Run functions + Cloud Scheduler. Os scripts são escritos como funções Python puras, então dá para migrar para DAGs do Composer depois, se o projeto continuar.

Jobs previstos:

| Job | Frequência | Grava em |
|-----|------------|----------|
| `carregar_gtfs` | diário (ou uma vez, se for estático) | `gtfs.*` (routes, trips, stop_times, stops, shapes, calendar) |
| `ingerir_gps` | a cada 1-5 min (histórico; o tempo real fica com o Bus checker) | `gps.posicoes` |
| `ingerir_eventos_via` | a cada 5-15 min | `eventos.via` |
| `calcular_metricas_oficiais` | a cada 15 min + diário | `analytics.metricas_*` |

Rede: as functions alcançam o Postgres da VM pelo **IP interno**, via Direct VPC egress (ou Serverless VPC Access connector). A porta 5432 nunca fica pública.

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
- Cada card mostra: resumo técnico, métricas com origem (tool + valores), evidência do cidadão (foto, transcrição do áudio), eventos na via próximos, ação proposta e parecer do Auditor.
- Botões: **Aprovar**, **Editar ação**, **Rejeitar** (comentário obrigatório ao editar ou rejeitar).
- Sub-aba **Histórico**: o log auditável, com o filtro "IA propôs X, humano decidiu Y".
- Indicadores no topo: casos pendentes, tempo médio até a decisão, taxa de aprovação sem edição.

**Aba 2: Mapa ao vivo**
- Traçado da linha (GTFS `shapes.txt`) e paradas.
- Posição dos ônibus (Bus checker → Redis → WebSocket), com destaque para veículos em comboio e trechos com buraco de headway.
- Eventos na via (Advents checker): obras, acidentes, alagamentos.
- Pinos dos relatos dos cidadãos (cor = urgência; tamanho = quantidade de relatos agrupados).
- Clicar num pino ou num alerta abre o card correspondente da Aba 1.
- Filtro por linha e por janela de tempo (com o "relógio simulado", se os dados forem históricos).

**Aba 3: Visão SMTR (ranking + insights)**
- Ranking de linhas por: % de viagens fora do contrato (script oficial) × número de relatos.
- Heatmap linha × faixa horária × dia da semana.
- Visão por operadora/consórcio, se o GTFS trouxer `agency`.
- Cards de insight escritos pelo **Agente Analista**, cada um com botão "ver evidência".

### 7.3 Agente Analista (6º agente)

Roda no Worker, num grafo separado do relato: sob demanda (botão "gerar análise" → job na fila) ou agendado (ex.: fim do dia). Não pausa nada e não toma ação; só gera texto para a Aba 3.

```mermaid
flowchart LR
    classDef agent fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef data fill:#e8f5e9,stroke:#2e7d32,color:#000
    classDef rule fill:#ede7f6,stroke:#5e35b1,color:#000

    Q["Pergunta ou agendamento<br/>ex.: 'linhas críticas da semana'"]:::rule
    AN["Agente Analista<br/>(tool calling)"]:::agent
    T1[("sql_query<br/>(SQL executer, só leitura)")]:::data
    T2[("get_official_metrics<br/>janela histórica")]:::data
    T3[("get_reference_table<br/>(Document Reader)")]:::data
    CHK{"Checagem: todo número<br/>tem tool_call_id?"}:::rule
    OUT["Insight salvo no Postgres<br/>→ Aba 3"]:::rule

    Q --> AN
    AN -.-> T1 & T2 & T3
    AN --> CHK
    CHK -- Sim --> OUT
    CHK -- Não --> AN
```

Exemplo de insight:

> A linha 474 teve buraco de headway entre 7h e 8h em 4 dos últimos 5 dias úteis (headway real médio de 31 min contra 10 min planejados), com 23 relatos de cidadãos no mesmo período. Sugestão: revisar a grade da manhã com a operadora.

### 7.4 De onde vem cada dado

| Elemento do dashboard | Fonte | Quem grava |
|-----------------------|-------|------------|
| Cards pendentes | checkpointer do LangGraph no Postgres (threads em `interrupt`) | Worker |
| Histórico de decisões | tabela `decisoes` | REST API (rota de decisão) |
| Pinos de relatos | tabela `relatos` (+ `cluster_id`) | REST (CRUD) + Worker (Triagem/Agrupar) |
| Posição dos ônibus | Redis | Bus checker (WS API) |
| Eventos na via | Redis (recentes) + `eventos.via` | Advents checker + pipeline |
| Alertas de comboio/buraco | `diagnosticos` + Bus checker | Worker + WS API |
| Ranking e heatmap | `analytics.metricas_*` + `relatos` | pipeline de ingestão |
| Cards de insight | tabela `insights` | Agente Analista (Worker) |

### 7.5 Rotas

**REST Open API**

| Método | Rota | Uso |
|--------|------|-----|
| POST | `/webhooks/waha` | entrada do WhatsApp |
| GET/POST/PATCH | `/denuncias` | CRUD de denúncias |
| GET | `/eventos-via?lat=&lon=&raio=` | query advents street |
| GET | `/dashboard/pendentes` | cards da Aba 1 |
| POST | `/dashboard/decisao/{relato_id}` | aprovar/editar/rejeitar → enfileira `resume` |
| GET | `/dashboard/historico` | log auditável |
| GET | `/dashboard/ranking?periodo=` | Aba 3 |
| POST | `/dashboard/insights/gerar` | enfileira o Agente Analista |

**WS API**

| Canal | Mensagens |
|-------|-----------|
| `ws /ws/operador` | `caso_pendente`, `caso_resolvido`, `etapa_grafo` (para mostrar o agente "pensando"), `alerta_comboio` |
| `ws /ws/mapa?linha=` | `posicoes`, `eventos_via`, `relato_novo` |

### 7.6 Cuidado com o escopo

O dashboard não pode virar um segundo produto e roubar tempo do fluxo principal. Ordem de corte se o tempo apertar:

1. Aba 3 com dados pré-calculados e 2 ou 3 insights gerados antes da apresentação.
2. Mapa só com a linha do cenário da demo.
3. A Aba 1 nunca sai: é o HITL.

### 7.7 Implementação do front (Next.js + shadcn/ui)

O front é só interface: **nenhuma regra de negócio nas route handlers do Next.js**. Tudo passa pela REST API e pela WS API em Python.

| Item | Proposta |
|------|----------|
| Framework | Next.js (App Router) + TypeScript |
| Componentes | shadcn/ui (Tailwind): `Card` para os casos da fila, `Dialog`/`Sheet` para o detalhe e a edição da ação, `Badge` para severidade, `Tabs` para as 3 abas, `Table` para histórico e ranking, `Textarea` para o comentário obrigatório, `Sonner` (toast) para caso novo |
| Gráficos | componente `Chart` do shadcn/ui (Recharts) para ranking e indicadores; heatmap como grade de células |
| Mapa | react-leaflet ou MapLibre GL, carregado só no cliente (`dynamic(..., { ssr: false })`) |
| Tempo real | hook `useWebSocket` conectando em `/ws/operador` e `/ws/mapa` |
| Dados da REST | TanStack Query (cache, refetch e atualização otimista ao aprovar/rejeitar) |
| Tipos | gerados a partir do OpenAPI do FastAPI (`openapi-typescript`), para o front e o backend não divergirem |

Rotas do front:

| Rota | Tela |
|------|------|
| `/operacao` | Aba 1: fila de decisões + histórico |
| `/mapa` | Aba 2: mapa ao vivo |
| `/smtr` | Aba 3: ranking, heatmap e insights |
| `/casos/[relatoId]` | detalhe de um caso (evidência, métricas, parecer do Auditor, linha do tempo do grafo) |
| `/simulador` | simulador de WhatsApp (plano B da demo) |

---

## 8. Deploy na GCP

```mermaid
flowchart TB
    classDef gcp fill:#e8f0fe,stroke:#1a73e8,color:#000
    classDef svc fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef store fill:#ede7f6,stroke:#5e35b1,color:#000

    USER["Operador / júri<br/>(navegador)"]
    ZAP["WhatsApp"]

    subgraph GCP["Projeto GCP"]
        subgraph VPC["VPC"]
            subgraph VM["VM Compute Engine: docker compose"]
                NGINX["Nginx<br/>reverse proxy + HTTPS<br/>(únicas portas: 80/443)"]:::svc
                CERT["certbot<br/>(renova o certificado)"]:::svc
                FRONT["dashboard<br/>Next.js + shadcn/ui"]:::svc
                API["rest-api"]:::svc
                WSAPI["ws-api"]:::svc
                WK["worker (N réplicas)"]:::svc
                WAHA["waha"]:::svc
                PG[("postgres + postgis<br/>disco persistente")]:::store
                RD[("redis")]:::store
            end
            FN["Cloud Run functions<br/>(ingestão)"]:::gcp
        end
        SCH["Cloud Scheduler"]:::gcp
        SM["Secret Manager"]:::gcp
        VX["Vertex AI (Gemini)"]:::gcp
    end

    USER --> NGINX
    NGINX --> FRONT & API & WSAPI
    CERT -.->|certificado| NGINX
    ZAP <--> WAHA
    API & WSAPI & WK --> PG & RD
    WK --> VX
    WK --> WAHA
    SCH --> FN -->|IP interno| PG
    VM -.->|lê na inicialização| SM
```

| Item | Proposta |
|------|----------|
| VM | Compute Engine, Ubuntu LTS, `e2-standard-4` (4 vCPU, 16 GB) como ponto de partida; Docker + docker compose |
| Containers | os serviços do `compose.yaml` (ver 8.1): `nginx`, `rest-api`, `ws-api`, `worker`, `waha`, `postgres` (imagem PostGIS), `redis`, `dashboard`, mais `migrate`, `certbot` e `ingestao` |
| Imagem Python | uma imagem base comum para os serviços Python; cada serviço muda só o comando (`uvicorn ...`, `procrastinate worker`, etc.) |
| Imagem do front | Node LTS com o build `output: "standalone"` do Next.js, rodando `node server.js` atrás do Nginx |
| HTTPS | Nginx terminando o TLS com certificado Let's Encrypt emitido e renovado por um container `certbot`; precisa de um domínio (ou um nome via sslip.io/nip.io apontando para o IP estático da VM) |
| Firewall | só 80/443 abertos; SSH via IAP; Postgres, Redis e WAHA sem porta pública |
| Gemini | Vertex AI autenticado pela service account da VM (sem API key no código) |
| Segredos | Secret Manager (senha do Postgres, API key do WAHA), carregados num `.env` na inicialização |
| Dados persistentes | disco persistente para o volume do Postgres e da sessão do WAHA; snapshot agendado do disco |
| Ingestão | Cloud Run functions + Cloud Scheduler, com Direct VPC egress para o IP interno da VM |

### 8.1 Docker Compose (local e VM)

**Requisito: o sistema inteiro sobe com `docker compose`.** O mesmo `compose.yaml` roda no notebook de qualquer pessoa do time e na VM. A diferença entre os dois fica só em variáveis de ambiente e num arquivo de override.

```mermaid
flowchart LR
    classDef svc fill:#fff3e0,stroke:#ef6c00,color:#000
    classDef store fill:#ede7f6,stroke:#5e35b1,color:#000
    classDef job fill:#e8f5e9,stroke:#2e7d32,color:#000

    subgraph PUB["rede: edge"]
        NGINX["nginx :80/:443"]:::svc
        CERT["certbot"]:::job
    end
    subgraph INT["rede: interna"]
        DASH["dashboard (Next.js)"]:::svc
        API["rest-api"]:::svc
        WS["ws-api"]:::svc
        WK["worker"]:::svc
        WAHA["waha"]:::svc
        MIG["migrate (one-shot)"]:::job
        ING["ingestao (profile)"]:::job
        PG[("postgres + postgis")]:::store
        RD[("redis")]:::store
    end

    NGINX --> DASH & API & WS
    CERT -.-> NGINX
    MIG --> PG
    API & WS & WK & ING --> PG
    API & WS & WK --> RD
    WAHA -->|webhook| API
    WK --> WAHA
```

| Serviço | Imagem / build | Comando | Depende de | Volume | Porta exposta |
|---------|----------------|---------|------------|--------|---------------|
| `postgres` | `postgis/postgis` | padrão | — | `pgdata` | nenhuma (só em dev, opcional) |
| `redis` | `redis` | padrão | — | — | nenhuma |
| `migrate` | build `./backend` | `alembic upgrade head` + schema da fila (Procrastinate) | `postgres` saudável | — | — |
| `rest-api` | build `./backend` | `uvicorn rest_api.main:app` | `migrate` concluído, `redis` | — | via Nginx |
| `ws-api` | build `./backend` | `uvicorn ws_api.main:app` | `migrate` concluído, `redis` | — | via Nginx |
| `worker` | build `./backend` | `procrastinate worker` (roda o LangGraph) | `migrate` concluído, `redis`, `waha` | — | nenhuma |
| `waha` | `devlikeapro/waha` | padrão | — | `waha-sessions` | nenhuma (painel só em dev) |
| `dashboard` | build `./frontend` | `node server.js` | `rest-api`, `ws-api` | — | via Nginx |
| `nginx` | `nginx` (stable-alpine) | `nginx/nginx.conf` | `dashboard`, `rest-api`, `ws-api` | `certbot-www`, `certbot-certs` (leitura) | **80/443** |
| `certbot` | `certbot/certbot` | emite o certificado (webroot) e roda `certbot renew` em loop; só em produção | `nginx` | `certbot-www`, `certbot-certs` | — |
| `ingestao` | build `./ingestao` | roda os jobs de carga uma vez ou em loop | `migrate` concluído | — | — |

Regras:
- **Uma imagem Python para os 4 serviços de backend** (`migrate`, `rest-api`, `ws-api`, `worker`); muda só o `command`.
- **Healthchecks** em `postgres` (`pg_isready`), `redis` (`redis-cli ping`) e nas APIs (`/health`), com `depends_on: condition: service_healthy` / `service_completed_successfully` para a ordem de subida ficar certa.
- **Duas redes:** `edge` (só o Nginx) e `interna` (todo o resto). Só o Nginx publica porta.
- **Escala do worker:** `docker compose up --scale worker=3`.
- **`restart: unless-stopped`** em tudo que é serviço de longa duração.

#### Nginx como proxy reverso

O Nginx é a **única porta de entrada** do sistema. Tudo que vem de fora (navegador do operador, júri) passa por ele; os serviços internos só conversam pela rede `interna`.

| Caminho | Destino | Observações |
|---------|---------|-------------|
| `/api/*` | `rest-api:8000` | remove o prefixo `/api` (FastAPI com `root_path="/api"` para o OpenAPI/Swagger continuar certo) |
| `/ws/*` | `ws-api:8001` | WebSocket: `Upgrade`/`Connection`, `proxy_http_version 1.1`, timeout de leitura longo |
| `/*` | `dashboard:3000` | Next.js; arquivos `/_next/static/*` com cache longo |
| `/.well-known/acme-challenge/*` | volume do certbot | só em produção, para emitir/renovar o certificado |

Fora do Nginx de propósito:
- **Webhook do WAHA:** o WAHA chama `http://rest-api:8000/webhooks/waha` direto pela rede interna; não passa pelo proxy nem fica exposto.
- **Painel do WAHA, Postgres e Redis:** sem rota no Nginx.

Configurações previstas:

| Tema | Configuração |
|------|--------------|
| Headers repassados | `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto` (o FastAPI roda com `--proxy-headers`) |
| WebSocket | `map $http_upgrade $connection_upgrade`; `proxy_read_timeout` / `proxy_send_timeout` de 1h em `/ws/` |
| Upload | `client_max_body_size` ~20 MB (fotos e áudios do simulador) |
| Rate limit | `limit_req_zone` em `/api/` (ex.: 10 req/s por IP, com burst) |
| Compressão | `gzip` para JSON, JS e CSS |
| Segurança | `server_tokens off`; em produção, HSTS e redirect 80 → 443 |
| Resolução de nomes | upstreams pelo nome do serviço do compose (`rest-api`, `ws-api`, `dashboard`); com `--scale`, o DNS do Docker distribui entre réplicas |

Esboço do `nginx.conf` (ilustrativo, ainda não implementado):

```nginx
map $http_upgrade $connection_upgrade { default upgrade; '' close; }
limit_req_zone $binary_remote_addr zone=api:10m rate=10r/s;

upstream rest_api  { server rest-api:8000; }
upstream ws_api    { server ws-api:8001; }
upstream dashboard { server dashboard:3000; }

server {
    listen 80;
    server_name _;
    client_max_body_size 20m;
    server_tokens off;

    location /api/ {
        limit_req zone=api burst=20 nodelay;
        proxy_pass http://rest_api/;
        include /etc/nginx/proxy_headers.conf;
    }

    location /ws/ {
        proxy_pass http://ws_api;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 3600s;
        include /etc/nginx/proxy_headers.conf;
    }

    location / {
        proxy_pass http://dashboard;
        include /etc/nginx/proxy_headers.conf;
    }
}
```

Em produção, o `prod.conf` acrescenta o bloco `listen 443 ssl` com os certificados do volume do certbot e transforma o `listen 80` num redirect para HTTPS (mantendo só o `/.well-known/acme-challenge/`).

O front chama sempre caminhos relativos (`/api/...` e `/ws/...`), então o mesmo build do Next.js funciona em `localhost` e no domínio da VM sem CORS.

#### Ingestão dentro e fora do compose

Os scripts de ingestão ficam num pacote Python único (`ingestao/`) com uma função por job. Esse mesmo código roda de dois jeitos:

| Ambiente | Como roda |
|----------|-----------|
| Local / demo | serviço `ingestao` no compose, ativado por profile: `docker compose --profile ingestao up` (carga inicial + loop periódico) |
| GCP | o mesmo pacote empacotado em Cloud Run functions disparadas pelo Cloud Scheduler (ou DAGs do Composer) |

Assim ninguém precisa da GCP para desenvolver, e a demo pode rodar inteira na VM mesmo se as functions não estiverem prontas.

#### Arquivos

```text
compose.yaml              # serviços, redes, volumes, healthchecks
compose.override.yaml     # dev: hot reload, portas do postgres/waha abertas, volumes de código
compose.prod.yaml         # VM: sem portas extras, Nginx com TLS + certbot
.env.example              # todas as variáveis (sem valores secretos)
nginx/nginx.conf          # proxy, WebSocket, headers, limites
nginx/conf.d/dev.conf     # só HTTP (localhost)
nginx/conf.d/prod.conf    # HTTPS + redirect 80 → 443
backend/Dockerfile        # imagem Python única
frontend/Dockerfile       # Next.js standalone
ingestao/Dockerfile
```

Comandos:

```bash
docker compose up -d
```

```bash
docker compose -f compose.yaml -f compose.prod.yaml up -d
```

#### Diferenças entre local e VM

| | Local | VM |
|---|---|---|
| Arquivos | `compose.yaml` + `compose.override.yaml` (automático) | `compose.yaml` + `compose.prod.yaml` |
| Gemini | API key do Gemini no `.env` local **ou** credenciais do gcloud montadas no container | Vertex AI pela service account da VM |
| Segredos | `.env` local (fora do git) | `.env` gerado a partir do Secret Manager |
| HTTPS | `http://localhost` (Nginx só em HTTP) | Nginx com TLS + certbot |
| WhatsApp | WAHA pareado com o número de teste, ou só o `/simulador` | WAHA pareado com o número da demo |
| Código | volumes montados + hot reload | imagens construídas |

#### HTTPS com certbot: passo a passo na VM

O certbot roda como container no compose (só em produção), compartilhando dois volumes com o Nginx:

| Volume | Montado em | Para quê |
|--------|------------|----------|
| `certbot-www` | Nginx: `/var/www/certbot` (leitura) · certbot: `/var/www/certbot` | arquivos do desafio HTTP-01 (`/.well-known/acme-challenge/`) |
| `certbot-certs` | Nginx: `/etc/letsencrypt` (leitura) · certbot: `/etc/letsencrypt` | certificados e chaves emitidos |

**Pré-requisitos**
1. IP externo **estático** reservado para a VM.
2. Registro DNS `A` do domínio apontando para esse IP (ou um nome sslip.io/nip.io, que já resolve para o IP).
3. Regras de firewall da GCP liberando **80 e 443** para a VM (a 80 é obrigatória para o desafio HTTP-01 e para o redirect).

**Primeira emissão** (o Nginx não sobe com `listen 443` se o certificado ainda não existe)

1. Subir o Nginx só com o `listen 80`, servindo `/.well-known/acme-challenge/` a partir de `/var/www/certbot` (o resto pode já ir para os serviços).
2. Testar contra o ambiente de staging da Let's Encrypt, para não esbarrar no limite de emissões se algo estiver errado:

```bash
docker compose -f compose.yaml -f compose.prod.yaml run --rm certbot certonly --webroot -w /var/www/certbot -d DOMINIO --email EMAIL_DO_TIME --agree-tos --no-eff-email --staging
```

3. Funcionou? Emitir o certificado real (mesmo comando, sem `--staging` e com `--force-renewal`).
4. Ativar o `prod.conf` (bloco `listen 443 ssl` apontando para `/etc/letsencrypt/live/DOMINIO/fullchain.pem` e `privkey.pem`; `listen 80` vira redirect, exceto o `/.well-known/acme-challenge/`).
5. Recarregar o Nginx:

```bash
docker compose -f compose.yaml -f compose.prod.yaml exec nginx nginx -s reload
```

**Renovação**
- O serviço `certbot` fica rodando `certbot renew` a cada 12h (o certificado vale 90 dias; só renova quando faltam menos de 30).
- O Nginx precisa recarregar para usar o certificado novo: um loop no próprio container do Nginx rodando `nginx -s reload` a cada 6h resolve sem precisar dar ao certbot acesso ao Docker.
- Teste da renovação sem emitir nada:

```bash
docker compose -f compose.yaml -f compose.prod.yaml run --rm certbot renew --dry-run
```

**Erros comuns**

| Sintoma | Causa provável |
|---------|----------------|
| desafio falha com timeout | porta 80 fechada no firewall da GCP ou DNS ainda não propagou |
| desafio falha com 404 | `location /.well-known/acme-challenge/` ausente ou volume `certbot-www` montado em caminho diferente nos dois containers |
| Nginx não sobe após ativar o 443 | certificado ainda não emitido ou caminho em `/etc/letsencrypt/live/` errado |
| "too many certificates" | muitas emissões reais seguidas: usar `--staging` até tudo funcionar |

Alternativa, se preferirem: instalar o certbot direto na VM (fora do Docker) com o plugin webroot apontando para a mesma pasta, e usar o timer de renovação do sistema com `--deploy-hook` recarregando o Nginx do compose.

---

## 9. Stack resumida

| Camada | Pacotes |
|--------|---------|
| APIs | FastAPI, Uvicorn, Pydantic, websockets |
| Agentes | LangGraph, `langgraph-checkpoint-postgres`, LangChain, `langchain-google-vertexai` |
| Fila | Procrastinate (Postgres) |
| Banco | Postgres + PostGIS, SQLAlchemy ou psycopg 3, Alembic para migrações |
| Cache / realtime | Redis (`redis-py` asyncio, pub/sub) |
| Dados | pandas ou polars, GeoPandas/Shapely se precisar, script de medição oficial |
| Front | Next.js, TypeScript, shadcn/ui, Tailwind, TanStack Query, react-leaflet ou MapLibre |
| WhatsApp | WAHA (container) + `httpx` para chamar a API |
| Ingestão | Cloud Run functions (Python) + Cloud Scheduler; Composer como alternativa |
| Infra | Docker Compose (local e na VM), Nginx + certbot, Secret Manager |

---

## 10. Perguntas em aberto

**Dados**
- [ ] Qual o formato exato dos dados do hackathon (GTFS estático? GPS em CSV ou API? janela de datas)?
- [ ] O script de medição oficial roda como função Python ou CLI? Quais métricas ele devolve? Dá para rodar dentro das functions?
- [ ] Os dados são históricos? Se sim, a demo precisa de um "relógio simulado" para que "agora" caia numa janela com dados.
- [ ] Quais limiares oficiais definem comboio e descumprimento de contrato?
- [ ] Qual a fonte dos eventos na via ("advents street") e com que frequência atualiza?
- [ ] O GTFS traz `shapes.txt` e `agency` (operadora/consórcio)? Isso define o mapa e a visão por operadora.
- [ ] Quanto histórico de GPS temos? Define se o ranking e o heatmap da Aba 3 são viáveis com dados reais.

**Produto**
- [ ] Qual o catálogo de ações que o operador pode aprovar?
- [ ] Confirmar com quem conhece a operação o que COR e SMTR de fato precisam ver (as divisões da seção 7.1 são hipótese).

**Técnicas**
- [ ] WAHA Core ou Plus? Confirmar suporte a receber áudio e foto na versão/engine escolhida.
- [ ] Número de WhatsApp dedicado para a demo.
- [ ] Composer ou Cloud Run functions? (recomendação: functions)
- [ ] Fila: Procrastinate (Postgres, como o pg-boss do desenho) ou arq/RQ (Redis)? (recomendação: Procrastinate)
- [ ] Mapa no front: react-leaflet (mais simples) ou MapLibre GL (mais bonito, melhor com muitos pontos)?
- [ ] Autenticação do dashboard: login simples para operador COR / SMTR ou sem login na demo?
- [ ] Domínio para o HTTPS.
