# Proposal

## Why

Atualmente na Nimbus, processos de admissão e desligamento são manuais, lentos e suscetíveis a falhas operacionais críticas, como acessos esquecidos para ex-funcionários ou acessos duplicados durante falhas de rede. A empresa precisa automatizar a esteira de acessos utilizando agentes inteligentes construídos com o Google ADK e Gemini, garantindo que o modelo interprete pedidos em texto livre em português, mas que toda concessão de acessos seja estritamente governada por política determinística em código, com idempotência absoluta e aprovação humana para privilégios sensíveis.

## What Changes

- Criação de uma API HTTP em Python (FastAPI/Uvicorn na porta 8000) seguindo o contrato oficial do desafio para recebimento de pedidos, respostas a pendências, consulta de status e trilha de auditoria.
- Implementação de um Agente de Triagem com Google ADK 2.x e Gemini para interpretar pedidos em linguagem natural e conectar ao servidor MCP do diretório da empresa (`http://localhost:8765/mcp`).
- Validação automática de integridade com o diretório: se faltar time, cargo ou nível (ou se os dados fornecidos não existirem), o fluxo interrompe e abre pendência `dado_faltante` sem inventar valores.
- Motor de política em código determinístico que lê `dados/politica.json` para computar a união de acessos (`todos` + `por_time` + `por_nivel`) e isolar acessos sensíveis.
- Workflow com bifurcação paralela (ADK Parallel Branches) e Human-in-the-Loop (HITL):
  - Ramo de acessos não-sensíveis é provisionado imediatamente nos 4 sistemas em paralelo.
  - Ramo de acessos sensíveis entra em suspensão (`RequestInput`) aguardando aprovação explícita do gestor do time.
- Cliente HTTP resiliente com idempotência estrita nos 4 sistemas simulados (E-mail, GitHub, Chat e Nuvem):
  - Chat utiliza cabeçalho `Idempotency-Key`.
  - Nuvem realiza verificação preventiva (`GET /nuvem/papeis?email=...`) antes de retentar após falha `504` (`grava_e_falha`) para impedir qualquer efeito `duplicado`.
  - E-mail trata `409` como sucesso idempotente.
  - GitHub trata `200` (`ja_era_membro`) como idempotente.
- Desligamento completo e paralelo nos 4 sistemas, sem deixar sobras e sem afetar outros colaboradores.
- Trilha de auditoria e sessões de workflow persistentes em banco de dados local (SQLite), garantindo sobrevivência ao reinício da API (Ctrl+C).

## Capabilities

### New Capabilities
- `esteira-acessos`: Esteira completa de concessão e revogação de acessos corporativos na Nimbus via Google ADK, integrando interpretação em linguagem natural, MCP, política determinística, provisionamento paralelo nos 4 sistemas, tolerância a falhas e aprovação humana para acessos sensíveis.

### Modified Capabilities
<!-- Nenhuma capacidade existente modificada -->

## Impact

- **Dependências**: Adição de `google-adk==2.2.0` no `pyproject.toml`.
- **Código**: Criação do pacote `esteira/` contendo API, agente MCP, workflow ADK, cliente de sistemas resiliente e persistência da trilha/estado.
- **Ambiente/Sistemas**: Consome `http://localhost:8100` (sistemas simulados) e `http://localhost:8765/mcp` (diretório). Não altera `dados/`, `nimbus/` ou `testes/`.
- **Compatibilidade**: Garante compatibilidade integral com o verificador `nimbus-verificar` e com o fluxo automatizado do avaliador.
