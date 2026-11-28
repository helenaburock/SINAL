# Sinal

> Você faz sinal pro ônibus. Agora a cidade faz sinal de volta.

O Sinal é um canal no WhatsApp entre quem anda de ônibus no Rio e quem opera o transporte da cidade. O passageiro pergunta ou denuncia por **áudio, foto, vídeo ou texto**. Agentes de IA entendem a mensagem, cruzam com os dados oficiais da SMTR e respondem. Quando é uma denúncia, um operador da prefeitura confere antes de qualquer aviso.

| | |
|---|---|
| **Time** | [Nome do time] |
| **Integrantes** | [Nome 1], [Nome 2], [Nome 3], [Nome 4] |
| **Trilha** | Prefeitura do Rio · Monitor Inteligente da Mobilidade (Desafio 10 da SMTR) |
| **Deploy** | [link do deploy] |
| **Vídeo demo** | [link, opcional] |

---

## Problema

**Quem tem a dor:** duas pessoas, dos dois lados do mesmo problema.

**O passageiro.** Cerca de 3 milhões de pessoas por dia usam o transporte municipal do Rio. No ponto, ninguém sabe quando o próximo ônibus chega:

- os apps mostram o horário de tabela, que muitas vezes já não vale;
- existe canal para reclamar, mas ele não funciona em tempo real;
- cada solução nova pede mais um app para baixar.

**A operação da prefeitura (SMTR / COR).** A SMTR recebe o GPS de toda a frota, mas não cruza esse dado com o planejado em tempo real. Segundo o Anexo I do Desafio Rio 2025:

- atrasos, viagens que não saíram e desvios só são apurados em D+1 ou H+3;
- as marcações automáticas que existem são imprecisas;
- mais de 200 servidores trabalham sem uma base que mostre, na hora, o que deu errado.

**Quanto custa hoje:** tempo de espera sem informação para o passageiro, e decisões operacionais tomadas horas ou um dia depois do problema.

---

## Resumo da solução

Uma mensagem no WhatsApp segue um de dois caminhos:

| | Consulta | Denúncia |
|---|---|---|
| **Exemplo** | "O 371 tá vindo?" | Foto do ponto lotado: "o anterior não passou" |
| **O que a IA faz** | Entende a pergunta, consulta GPS, GTFS e previsão | Entende o relato, investiga nos dados, um segundo modelo audita |
| **Humano?** | Não. Resposta automática em segundos | Sim. Um operador confere se é verídico |
| **Resposta** | Previsão de chegada no WhatsApp | Aviso ao passageiro e registro auditável |

Além disso, um **detector** vigia o GPS o tempo todo e gera alertas de atraso, comboio e buraco de intervalo, mesmo sem reclamação.

A prefeitura acompanha tudo num **painel do operador**: denúncias para verificar, mapa ao vivo, alertas do detector e histórico das decisões.

---

## Arquitetura e abordagem

```mermaid
flowchart LR
    classDef agent fill:#14C2B3,stroke:#15110E,color:#15110E
    classDef human fill:#FF7A1A,stroke:#15110E,color:#15110E
    classDef io fill:#15110E,stroke:#15110E,color:#FFF6EF
    classDef data fill:#FFF6EF,stroke:#15110E,color:#15110E

    P["Passageiro<br/>WhatsApp"]:::io --> T["Triagem multimodal<br/>(agente)"]:::agent
    T --> I["Investigador<br/>(agente)"]:::agent
    D[("Dados oficiais<br/>GPS · GTFS · previsão<br/>script de medição")]:::data --> I
    I -- consulta --> C["Comunicador<br/>(agente)"]:::agent
    I -- denúncia --> A["Auditor<br/>(outro modelo)"]:::agent
    A --> O["Operador<br/>confere se é verídico"]:::human
    D --> DT["Detector<br/>(vigia o GPS)"]:::agent
    DT --> O
    O --> C
    C -- resposta --> P
```

**Onde estão os agentes** (LangGraph):

| Agente | Papel |
|---|---|
| Triagem multimodal | Entende áudio, foto, vídeo e texto e extrai linha, local e tipo de mensagem |
| Investigador | Usa ferramentas para consultar GPS, GTFS, previsões e o script de medição oficial |
| Auditor | Um modelo diferente do que gerou o diagnóstico confere cada número |
| Detector | Procura atraso, comboio e buraco de intervalo no GPS |
| Comunicador | Escreve a resposta em linguagem simples e envia pelo WhatsApp |

**Onde entra a decisão humana:** toda denúncia e todo alerta do detector param no painel do operador (`interrupt()` do LangGraph). O operador marca como verídico, não verídico ou ajusta o aviso, e a decisão fica registrada com autor, horário e evidência. Consultas simples não passam por humano.

**Regra contra alucinação:** o LLM interpreta e escreve; os números vêm sempre das ferramentas. Cada número do diagnóstico aponta para a chamada de ferramenta que o gerou, e o Auditor reprova números sem origem.

**Stack:**

| Camada | Tecnologia |
|---|---|
| Backend | Python, FastAPI (REST + WebSocket) |
| Agentes | LangGraph, LangChain |
| WhatsApp | WAHA (self-hosted) |
| Fila e dados | Postgres + PostGIS, Procrastinate, Redis |
| Front | Next.js, shadcn/ui |
| Infra | Docker Compose, Nginx, certbot, VM na GCP |
| Ingestão | Cloud Run functions (ou Cloud Composer) |

A arquitetura completa, com diagramas, rotas e decisões, está em [`docs/arquitetura.md`](docs/arquitetura.md).

**Como a IA foi usada para construir:** usamos o Claude Code para desenhar a arquitetura, escrever a documentação e montar a apresentação. [Completar com o uso de IA na escrita do código.]

---

## Como testar (para o júri)

> [Preencher quando o deploy estiver no ar.]

1. Abra [link do deploy] ou escaneie o QR code da apresentação, que abre o WhatsApp do Sinal.
2. **Consulta:** mande um áudio ou texto como "o 371 tá vindo?". A resposta chega sozinha, com a previsão.
3. **Denúncia:** mande uma foto ou um relato, como "ponto lotado, o anterior não passou".
4. Abra o painel do operador em [link do painel]. A denúncia aparece na fila com a análise da IA. Marque como verídica e veja a resposta chegar no WhatsApp.

Os dados são da janela histórica fornecida pelo desafio. O horário simulado aparece na tela.

Acesso de demonstração ao painel: enviado aos jurados por canal privado.

---

## Como rodar localmente

> [Preencher quando o código estiver no repositório.]

```bash
cp .env.example .env
```

```bash
docker compose up -d
```

---

## O que veio pronto

- **Dados:** GPS da frota e GTFS planejado, da SMTR (Prefeitura do Rio), fornecidos no repositório do Builders Day.
- **Scripts do desafio:** leitura dos dados, junção com o GTFS, linha de base e script de medição oficial.
- **Bibliotecas e serviços:** LangGraph, LangChain, FastAPI, Next.js, shadcn/ui, WAHA, Postgres, PostGIS, Redis, Procrastinate, Nginx, certbot.
- **Modelos de IA:** [nome dos modelos usados na triagem e na auditoria].

Fonte dos dados: SMTR, Prefeitura do Rio de Janeiro.
