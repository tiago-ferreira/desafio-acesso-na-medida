# Tasks

## 1. Configuração e Dependências

- [x] 1.1 Fixar a versão exata de `google-adk==2.2.0` no `pyproject.toml`, rodar `uv sync` e verificar se a importação do pacote funciona no ambiente.
- [x] 1.2 Criar o arquivo `.env.example` com os nomes de variáveis necessários (`GEMINI_API_KEY`, URLs dos serviços) e verificar se o `.env` está ignorado pelo Git.

## 2. Camada de Persistência e Modelos de Domínio

- [x] 2.1 Criar `esteira/modelos.py` definindo schemas Pydantic para os endpoints da API (`/pedidos`, `/respostas`, `/trilha`) e schemas de eventos de auditoria, verificando a validação de payloads.
- [x] 2.2 Criar `esteira/repositorio.py` com suporte a SQLite (`var/esteira.db`) para salvar e consultar pedidos, pendências e trilha de eventos, verificando a persistência após recriação da conexão.

## 3. Motor Determinístico de Política (Garantia 1)

- [x] 3.1 Criar `esteira/politica.py` que lê `dados/politica.json` e computa deterministicamente a união dos blocos `todos`, `por_time` e `por_nivel`, separando acessos padrão e sensíveis sem importar `nimbus/`.
- [x] 3.2 Criar testes unitários em `testes/test_politica.py` para validar o cálculo de acessos para todos os times e níveis (inclusive `plataforma` sênior) e verificar sucesso com `uv run pytest`.

## 4. Cliente HTTP Resiliente aos 4 Sistemas (Garantias 3 e 4)

- [x] 4.1 Criar `esteira/cliente_sistemas.py` com métodos assíncronos para interagir com E-mail, GitHub, Chat e Nuvem em `http://localhost:8100`.
- [x] 4.2 Implementar envio do cabeçalho `Idempotency-Key: f"{pedido_id}:{canal}:{email}"` no Chat e tratamento de status `409` no E-mail e `200` no GitHub como sucessos idempotentes.
- [x] 4.3 Implementar anti-duplicação na Nuvem: após falha `504` (`grava_e_falha`) ou timeout, executar `GET /nuvem/papeis?email=...` antes de qualquer retentativa para evitar chamada com efeito `duplicado`.
- [x] 4.4 Implementar paralelismo com `asyncio.gather` para disparar os 4 sistemas concorrentemente e verificar sobreposição temporal de chamadas no registro administrativo.

## 5. Agente de Triagem e Integração MCP

- [x] 5.1 Criar cliente MCP em `esteira/agente.py` conectando a `http://localhost:8765/mcp` e consumindo as ferramentas `listar_times`, `consultar_time`, `listar_cargos` e `consultar_colaborador`.
- [x] 5.2 Implementar o Agente com Google ADK e Gemini para interpretação de pedidos em português e extração do payload estruturado (tipo, pessoa, time, cargo, nível).
- [x] 5.3 Implementar a geração determinística do e-mail corporativo (`primeiro.ultimo@nimbus.dev`) e a emissão de pendência `dado_faltante` quando dados forem omitidos ou não existirem no diretório.

## 6. Grafo do Workflow ADK com Branches Paralelos e HITL (Garantias 2 e 5)

- [x] 6.1 Implementar `esteira/workflow.py` com o grafo do Google ADK para admissão, separando ramo não-sensível (imediato) e ramo sensível com suspensão `RequestInput`.
- [x] 6.2 Implementar o ramo de desligamento no grafo com revogação total e concorrente nos 4 sistemas até confirmação de remoção de todas as permissões.
- [x] 6.3 Implementar a retomada do workflow com a resposta humana (`{"aprovado": bool}` ou `{"texto": "..."}`) e integração com o registro de trilha.

## 7. API FastAPI e Contrato Oficial (Requisitos 7 e 8)

- [x] 7.1 Implementar `esteira/api.py` na porta 8000 com endpoints `POST /pedidos`, `POST /pedidos/{id}/respostas`, `GET /pedidos/{id}` e `GET /pedidos/{id}/trilha`, cumprindo status `200`, `201`, `404` e `409`.
- [x] 7.2 Implementar recuperação de pedidos pendentes na inicialização da API para sobrevivência garantida a reinício (Ctrl+C).
- [x] 7.3 Registrar script `nimbus-esteira` no `pyproject.toml` para inicializar a API via `uv run nimbus-esteira` e verificar subida na porta 8000.

## 8. Validação de Ponta a Ponta e README

- [x] 8.1 Executar os serviços simulados (`nimbus-sistemas`, `nimbus-diretorio`) e a API, rodando os 11 cenários do fluxo do avaliador com verificação via `nimbus-verificar`.
- [x] 8.2 Escrever o `README.md` final na raiz com as três seções obrigatórias: **Arquitetura**, **Garantias** (com ponteiros explícitos para arquivos e linhas) e **Como rodar**.
