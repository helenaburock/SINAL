# SINAL

> Você faz sinal pro ônibus. Agora a cidade faz sinal de volta.

O SINAL é um canal no WhatsApp entre quem anda de ônibus no Rio e quem opera o transporte da cidade. A pessoa pergunta ou denuncia por **texto, foto ou áudio**. Agentes de IA entendem a mensagem, medem com os dados da SMTR e respondem. Quando é uma denúncia grave, a resposta só sai depois que um operador da prefeitura decide.

| | |
|---|---|
| **Time** | Sinal |
| **Integrantes** | Helena Burock, Eduardo Sodré, Fernando Oliveira, Bruno Levy |
| **Trilha** | Prefeitura do Rio · Monitor Inteligente da Mobilidade (Desafio 10 da SMTR) |
| **Deploy** | [https://projects-handmade-vpn-acknowledge.trycloudflare.com/telemetria](https://projects-handmade-vpn-acknowledge.trycloudflare.com/telemetria) |
| **Vídeo demo** | [pasta no Google Drive](https://drive.google.com/drive/u/0/folders/1eMEISLFm5Ok8l5HexxyBBzGOgKuSo9y9) |

---

## Problema

**O passageiro.** Cerca de 3 milhões de pessoas por dia usam o transporte municipal do Rio. No ponto, ninguém sabe quando o próximo ônibus chega:

- os apps mostram o horário de tabela, que muitas vezes já não vale;
- existe canal para reclamar, mas ele não funciona em tempo real;
- cada solução nova pede mais um app para baixar.

**A operação da prefeitura (SMTR / COR).** A SMTR recebe o GPS de toda a frota, mas não cruza esse dado com o planejado em tempo real. Segundo o Anexo I do Desafio Rio 2025, atrasos e viagens que não saíram só são apurados em D+1 ou H+3, com marcações imprecisas, e mais de 200 servidores trabalham sem uma visão, na hora, do que deu errado.

---

## Resumo da solução

Toda mensagem passa primeiro por um agente que decide o caminho:

| Caminho | Exemplo | O que acontece | Humano? |
|---|---|---|---|
| **Consulta** | "quando o 483 chega na Rio Branco?" | O agente de ônibus mede com o GPS ao vivo, o GTFS e a chuva, e responde | Não |
| **Trajeto** | "qual ônibus vai do Méier ao Leblon?" | O mesmo agente procura as linhas no GTFS | Não |
| **Denúncia** | Foto do ponto lotado: "o 474 não passa há 40 min" | Grafo de agentes: triagem, investigação, auditoria, severidade e, se crítico, decisão do operador | Sim, quando crítico |

---

## O que está no código hoje

### Telas (servidas pelo próprio backend)

| Rota | Tela | Para quem |
|---|---|---|
| `/simulador` | Simulador de WhatsApp para mandar texto, foto e áudio | Passageiro (e júri) |
| `/onibus` | "Quando vem o ônibus": pergunta por texto ou áudio | Passageiro |
| `/operacao` | Fila de denúncias, decisão do operador e histórico | Operador (COR / SMTR) |
| `/telemetria` | Frota no GPS ao vivo, chuva, respostas dadas e mapa de calor | Operador e gestão |
| `/docs` | Documentação automática da API (FastAPI) | Desenvolvedor |

### Fluxo da denúncia (LangGraph)

```mermaid
flowchart TD
    classDef agent fill:#14C2B3,stroke:#15110E,color:#15110E
    classDef rule fill:#FFF6EF,stroke:#15110E,color:#15110E
    classDef human fill:#FF7A1A,stroke:#15110E,color:#15110E

    W["Mensagem no WhatsApp<br/>(WAHA ou simulador)"] --> R["Agente de rota<br/>denúncia · consulta · trajeto"]:::agent
    R -- consulta / trajeto --> O["Agente de ônibus<br/>GPS ao vivo · GTFS · chuva"]:::agent
    O --> RESP["Resposta no WhatsApp"]
    R -- denúncia --> T["Triagem multimodal<br/>texto, foto e áudio"]:::agent
    T -- falta linha, local ou problema --> E["Esclarecer<br/>(pausa e pergunta)"]:::rule
    E --> T
    T --> AG["Resolver e agrupar<br/>relatos parecidos"]:::rule
    AG --> I["Investigador<br/>(ferramentas)"]:::agent
    I --> AU["Auditor<br/>todo número precisa vir da medição"]:::rule
    AU -- reprovado, até 2x --> I
    AU --> S{"Severidade"}:::rule
    S -- rotina --> C["Comunicador"]:::agent
    S -- crítico --> P["Propositor de ação"]:::agent
    P --> H["Operador decide<br/>aprovar · editar · rejeitar"]:::human
    H --> L["Log da decisão"]:::rule
    L --> C
    C --> RESP
```

- **`relato_id` é o `thread_id` do LangGraph.** O pedido de esclarecimento e a decisão do operador pausam o grafo com `interrupt()`. A mensagem seguinte do cidadão, ou o clique no painel, retomam com `Command(resume=...)`.
- **Checkpointer:** Postgres quando `DATABASE_URL` aponta para Postgres; SQLite no arquivo local nos outros casos; memória nos testes.
- **Ações que o operador pode aprovar:** despachar reserva, segurar ônibus, alerta para a frota ou monitorar. A execução hoje é simulada e fica registrada em log.

### Agentes

| Agente | Arquivo | O que faz |
|---|---|---|
| Rota | `agentes.py` | Separa denúncia, consulta e trajeto, com regra de reserva quando o modelo não responde |
| Triagem multimodal | `triagem.py` | Lê texto e foto e extrai linha, local, problema e urgência. A regra de "relato completo" fica no código |
| Transcrição | `modelo.py` | Transforma áudio em texto antes da triagem |
| Investigador | `agentes.py` | Escreve o diagnóstico a partir das ferramentas |
| Auditor | `grafo.py` | **Regra, não LLM:** reprova qualquer número que não esteja nas medições. Na segunda reprovação, vale a frase da medição |
| Propositor | `agentes.py` | Sugere a ação operacional nos casos críticos |
| Comunicador | `agentes.py` | Responde ao cidadão, também auditado contra números sem origem |
| Analista | `agentes.py` | Gera insights para a SMTR no painel |
| Agente de ônibus | `agente_onibus.py` | Responde consultas e trajetos medindo com GPS, GTFS e chuva. O modelo só redige |

**Regra contra alucinação:** em todo o sistema, o modelo interpreta e escreve, e o código mede. Se um texto gerado citar um número que a medição não devolveu, ele é trocado pela frase da medição.

### Dados

| Fonte | Uso | Arquivo |
|---|---|---|
| GPS ao vivo da frota (GTFS-Realtime de ônibus e BRT, `dados.mobilidade.rio`) | Posição dos veículos, chegada, intervalo | `frota.py` |
| GTFS estático da SMTR | Linhas, trajetos, pontos e intervalo planejado | `catalogo.py` |
| Chuva do Alerta Rio | Contexto de atraso por chuva perto do trajeto | `frota.py` |
| Dados do desafio (exemplos, histórico de 3 sábados, modelos de entrega) | Carga no Postgres/PostGIS | `ingestao/carregar_mobilidade.py` |

### Integração com WhatsApp

- **Entrada:** `POST /webhooks/waha` recebe o evento `message` do WAHA, com texto, foto ou áudio. Mensagens repetidas (mesmo id do WAHA) são ignoradas.
- **Saída:** a resposta é enviada pelo `sendText` do WAHA quando `WAHA_BASE_URL` está configurado. No simulador, a resposta aparece só na tela.

### Stack

Python 3.11+, FastAPI, LangGraph (checkpoint SQLite e Postgres), SQLAlchemy, Gemini (API REST), WAHA, GTFS-Realtime bindings, Postgres + PostGIS (ingestão), pytest.

---

## Limitações conhecidas (o que é real e o que é demo)

- **Medições da denúncia:** as ferramentas do investigador (`ferramentas.py`) ainda usam um cenário fixo de demonstração para a **linha 474** (intervalo planejado de 10 min contra 31 min real e previsão de 7 min). Para outras linhas, a medição volta vazia e o texto não inventa número. A troca pela medição oficial vem da ingestão.
- **Consultas de ônibus:** usam o GPS e o GTFS de verdade, ao vivo.
- **Mapa de calor da telemetria:** é um mock fixo, espalhado por bairros do Rio, e não entra na fila real.
- **Ações operacionais:** a execução é simulada (log). Não há integração com a frota.
- **Modelo do auditor:** o desafio pede que quem avalia o alerta não seja o mesmo modelo que o gerou. Aqui o auditor é uma regra determinística, e os demais agentes usam Gemini.

---

## Como rodar localmente

Pré-requisitos: Python 3.11 ou mais novo, e uma chave da API do Gemini.

1. Instalar o backend:

```bash
cd backend
```

```bash
python -m venv .venv && source .venv/bin/activate
```

```bash
pip install -e ".[dev]"
```

2. Configurar o ambiente: copie o exemplo e preencha `GEMINI_API_KEY`. Sem `DATABASE_URL`, o banco é um SQLite em `backend/data/sinal.db`.

```bash
cp .env.example .env
```

3. Subir a API:

```bash
uvicorn rest_api.main:app --reload --port 8000
```

4. Abrir no navegador: `http://127.0.0.1:8000/simulador`, `/onibus`, `/operacao` e `/telemetria`.

**GTFS para as consultas de ônibus:** o agente de ônibus lê `data/mobilidade/referencias/gtfs_schedule.zip`, na raiz do repositório. O script de ingestão baixa esse arquivo. Também dá para baixá-lo direto do [repositório do desafio](https://github.com/jucmaluco/builders-day-rio/tree/main/mobilidade/referencias).

**Carga completa no Postgres (opcional):** precisa de Docker. O script sobe um container PostGIS (`sinal-postgres`), baixa os dados do desafio e carrega GTFS, exemplos e histórico.

```bash
python ingestao/carregar_mobilidade.py
```

**Testes:**

```bash
cd backend && pytest
```

São 54 testes, cobrindo triagem, agentes, webhook do WAHA, consulta de ônibus e telemetria.

### Variáveis de ambiente (`backend/.env`)

| Variável | Padrão | Para quê |
|---|---|---|
| `GEMINI_API_KEY` | vazio | Chave do Gemini. Sem ela, o sistema responde com mensagens de reserva |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Modelo usado pelos agentes |
| `DATABASE_URL` | SQLite local | Postgres para produção (também vira o checkpointer do LangGraph) |
| `WAHA_BASE_URL` | vazio | Endereço do WAHA. Vazio desliga o envio pelo WhatsApp |
| `WAHA_API_KEY` | vazio | Chave da API do WAHA |
| `WAHA_SESSION` | `default` | Sessão do WAHA |

---

## Como testar (para o júri)

> Deploy: https://projects-handmade-vpn-acknowledge.trycloudflare.com. As telas abaixo estão todas nesse endereço.

1. **Consulta:** abra [/onibus](https://projects-handmade-vpn-acknowledge.trycloudflare.com/onibus), ou mande no WhatsApp do SINAL, algo como "quando o 483 chega na Rio Branco?". A resposta sai sozinha, com os números medidos no GPS.
2. **Denúncia:** abra [/simulador](https://projects-handmade-vpn-acknowledge.trycloudflare.com/simulador) e mande "o 474 não passa há 40 min no ponto da Rio Branco", com ou sem foto. Se faltar algo, o SINAL pergunta.
3. **Decisão humana:** abra [/operacao](https://projects-handmade-vpn-acknowledge.trycloudflare.com/operacao). A denúncia aparece na fila com diagnóstico, parecer do auditor e ação sugerida. Aprove, edite ou rejeite, e veja a resposta chegar na conversa do simulador.
4. **Painel:** abra [/telemetria](https://projects-handmade-vpn-acknowledge.trycloudflare.com/telemetria) para ver a frota ao vivo e as respostas dadas.

Acesso de demonstração, se houver: enviado aos jurados por canal privado.

---

## Arquitetura alvo

O documento [`docs/arquitetura.md`](docs/arquitetura.md) descreve a arquitetura completa planejada: WAHA em produção, fila de jobs, WS API, front em Next.js, Docker Compose com Nginx e certbot, deploy em VM na GCP e ingestão agendada. Parte disso ainda não está no código. O que roda hoje é o que está descrito acima.

---

## Como a IA foi usada para construir

Usamos **Codex**, **Claude** e **Cursor** ao longo do projeto: para escrever e revisar o código, desenhar a arquitetura, escrever a documentação e montar a apresentação.

---

## O que veio pronto

- **Dados:** GPS da frota e GTFS da SMTR, chuva do Alerta Rio, e o acervo do desafio no [repositório do Builders Day](https://github.com/jucmaluco/builders-day-rio/tree/main/mobilidade).
- **Bibliotecas e serviços:** FastAPI, LangGraph, SQLAlchemy, pydantic-settings, httpx, gtfs-realtime-bindings, psycopg, WAHA, PostGIS, pytest.
- **Modelo de IA:** Gemini, do Google.
- **Ferramentas de IA para programar:** Codex, Claude e Cursor.

Fonte dos dados: SMTR e Alerta Rio, Prefeitura do Rio de Janeiro.
