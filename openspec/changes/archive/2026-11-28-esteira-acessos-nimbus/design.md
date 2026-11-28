# Design

## Context

A Nimbus exige uma esteira automatizada em Python com Google ADK 2.x e Gemini para admissão e desligamento corporativo. O ecossistema externo é composto por:
- Diretório da empresa servido via FastMCP (`http://localhost:8765/mcp`).
- Quatro sistemas simulados com latência deliberada (~800ms) e modos de falha (`indisponivel` 503, `grava_e_falha` 504) em `http://localhost:8100`.
- Verificador oficial `nimbus-verificar` que afere a conformidade exata dos acessos.

As restrições mandatórias exigem que os pacotes `dados/`, `nimbus/` e `testes/` permaneçam intocados e que nenhuma regra da política dependa do modelo de IA.

## Goals / Non-Goals

**Goals:**
- Implementar a API FastAPI na porta 8000 compatível com o contrato exato do desafio.
- Orquestrar o fluxo via Google ADK com suporte nativo a branches paralelos e Human-in-the-Loop (HITL).
- Garantir que os acessos não-sensíveis sejam provisionados imediatamente enquanto acessos sensíveis aguardam aprovação do gestor do time.
- Garantir idempotência absoluta nos 4 sistemas: zero chamadas com efeito `duplicado` no log administrativo.
- Assegurar persistência do estado e da trilha de auditoria para sobreviver a reinícios da API.
- Executar desligamento total e concorrente sem deixar sobras.

**Non-Goals:**
- Interface gráfica (UI) ou autenticação de usuários na API.
- Processamento concorrente de múltiplos pedidos simultâneos (o avaliador executa um por vez).
- Alteração de cargo/nível de colaboradores já ativos ou reativação de colaboradores desligados.

## Decisions

### 1. Arquitetura do Pacote `esteira/`
- **Decisão**: Isolar a solução dentro de um módulo novo `esteira/` contendo:
  - `api.py`: Aplicação FastAPI e rotas do contrato (`/pedidos`, `/pedidos/{id}/respostas`, etc.).
  - `agente.py`: Agente Gemini com cliente MCP integrado e saída estruturada via Pydantic.
  - `politica.py`: Motor determinístico de cálculo de acessos lendo `dados/politica.json`.
  - `cliente_sistemas.py`: Cliente HTTP assíncrono com resiliência, retry e anti-duplicação.
  - `workflow.py`: Grafo do Google ADK com branches paralelos e nós de pausa (`RequestInput`).
  - `repositorio.py`: Camada de persistência em SQLite (`var/esteira.db`) para pedidos, pendências e trilha.
  - `modelos.py`: Modelos Pydantic para schemas da API e eventos da trilha.
- **Alternativas consideradas**:
  - Manter tudo em memória: Descartado porque violaria o requisito de sobrevivência ao reinício da API (passos 7 e 11 do avaliador).

### 2. Orquestração e Paralelismo com Google ADK 2.x
- **Decisão**: Utilizar o modelo de grafo híbrido do Google ADK 2.x com bifurcação explícita entre acessos padrão e acessos sensíveis.
  - O ramo de acessos padrão executa o provisionamento paralelo imediatamente.
  - O ramo de acessos sensíveis avalia se há itens marcados como sensíveis. Havendo, cria a pendência de aprovação e aciona a pausa do ramo.
  - No ADK, a pausa de um ramo não bloqueia os ramos irmãos, permitindo que os acessos não-sensíveis sejam persistidos nos sistemas antes de o gestor responder.
- **Alternativas consideradas**:
  - Execução sequencial pura: Descartado, pois o avaliador verifica explicitamente sobreposição de intervalos temporais das requisições e a existência de acessos não-sensíveis durante a espera da aprovação.

### 3. Idempotência e Prevenção Ativa de Duplicação nos Sistemas
- **Decisão**: Adotar tratamento customizado por sistema no cliente HTTP:
  - **Chat**: Enviar o cabeçalho `Idempotency-Key: f"{pedido_id}:{canal}:{email}"` em toda chamada de adição de membro. Sob retentativas, o servidor simulado devolve status 200 com o registro anterior sem marcar `duplicado`.
  - **Nuvem**: Não possui idempotency key. Diante de qualquer erro `504` (`grava_e_falha`) ou timeout, o cliente **obrigatoriamente realiza `GET /nuvem/papeis?email=...` antes de qualquer retentativa de escrita**. Se a atribuição já estiver presente, considera sucesso. Se ausente, repete o `POST`.
  - **E-mail**: Tratar `409 Conflict` (`ja_existia`) como sucesso idempotente.
  - **GitHub**: Tratar `200` (`ja_era_membro`) como sucesso idempotente.
- **Alternativas consideradas**:
  - Retry cego com backoff em todos os sistemas: Inviável, geraria efeito `duplicado` na Nuvem sob `grava_e_falha`, violando o critério eliminatório do desafio.

### 4. Integração com Servidor MCP do Diretório
- **Decisão**: Conectar ao servidor FastMCP via cliente MCP HTTP em `http://localhost:8765/mcp`.
  - O agente utiliza ferramentas `listar_times`, `consultar_time`, `listar_cargos` e `consultar_colaborador`.
  - Todas as validações de existência de time, cargo e nível passam pelo MCP (gerando as evidências esperadas em `var/diretorio-consultas.log`).
  - Geração do e-mail corporativo: regra pura em código aplicando normalização NFKD (sem acentos, minúsculas, `primeiro.ultimo@nimbus.dev`).

### 5. Persistência e Sobrevivência ao Reinício da API
- **Decisão**: Utilizar SQLite (`var/esteira.db`) com tabelas:
  - `pedidos`: ID, texto original, tipo, pessoa, email, time, cargo, nível, situacao, acessos_criados, acessos_revogados.
  - `pendencias`: ID da pendência, pedido_id, tipo (`dado_faltante` | `aprovacao`), payload detalhado, status (`pendente` | `respondida`).
  - `trilha`: ID, pedido_id, timestamp ISO, etapa, detalhe.
- Toda transição de estado e requisição externa grava uma entrada de auditoria antes de responder ao cliente HTTP.

## Risks / Trade-offs

- **[Risco: Falha 504 na Nuvem com duplicação]** → **Mitigação**: Leitura de reconciliação com `GET /nuvem/papeis?email=...` prévia a qualquer repetição de `POST`.
- **[Risco: Reinício do processo com perda de pendência ativa]** → **Mitigação**: O estado do workflow e as pendências são persistidos atomicamente no SQLite; a API reconstrói o estado pendente na inicialização.
- **[Risco: Modelo Gemini inventar times similares (ex: "Jurídico")]** → **Mitigação**: O agente valida o retorno da ferramenta MCP `consultar_time`. Se `encontrado == False`, o fluxo interrompe e emite pendência `dado_faltante`.
- **[Risco: Latência ou esgotamento de cota do LLM]** → **Mitigação**: O modelo é acionado apenas na triagem e estruturação inicial. O cálculo de acessos, provisionamento e retentativas rodam em código puro determinístico.
