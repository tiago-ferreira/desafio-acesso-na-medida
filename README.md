# Acesso na Medida: A Esteira de Acessos da Nimbus

Este repositório contém a solução do desafio técnico de automação da esteira de acessos da Nimbus utilizando **Google ADK (2.2.0)**, modelos Gemini e Python 3.12+ gerenciado por `uv`.

A solução recebe pedidos de admissão e desligamento em texto livre em português, interpreta o pedido via **`LlmAgent` executado por `Runner`**, valida times/cargos/níveis/colaboradores no diretório corporativo via **MCP**, calcula os acessos de forma puramente determinística baseada na política da empresa, orquestra provisionamentos e revogações concorrentes nos quatro sistemas por meio do grafo **`Workflow`** (`START`, `Edge`, `FunctionNode`, `JoinNode`, `RequestInput`), suspende acessos sensíveis até aprovação do gestor com persistência de sessões em **`SqliteSessionService`** e mantém uma trilha de auditoria persistente em SQLite.

---

## 1. Arquitetura

A arquitetura foi estruturada em torno do **Google ADK 2.2.0**, desacoplando a interpretação em linguagem natural (`LlmAgent` + `Runner`) da orquestração determinística de políticas e provisionamento (`Workflow` + `App` + `Runner` + `SqliteSessionService`).

```
                                   START
                                     |
                                     v
                         +------------------------+
                         |  interpretar_pedido    | --> AgenteTriagem (LlmAgent + Runner,
                         |    (FunctionNode)      |     output_schema=ExtracaoPedido)
                         +-----------+------------+
                                     |
                                     v
                         +------------------------+
                  +----->|   validar_diretorio    |<======> [Servidor MCP]
                  |      |    (FunctionNode)      |         http://localhost:8765/mcp
                  |      +--+--------+---------+--+
                  |         |        |         |
       (dado_faltante)      |   (admissao)     | (desligamento)
                  |         |        |         |
                  v         |        v         v
        +-------------------+    +--------------------+   +-----------------------------------+
        | solicitar_dado_   |    | calcular_politica  |   |     Fan-out Desligamento (4x)     |
        | faltante          |    |  (FunctionNode)    |   | revogar_email | revogar_github    |
        | (RequestInput)    |    | dados/politica.json|   | revogar_chat  | revogar_nuvem     |
        +---------+---------+    +---------+----------+   +-----------------+-----------------+
                  |                        |                                |
                  v         +--------------+----------------+               v
        +-------------------+              |                |     +-------------------+
        | incorporar_       |              v                v     | join_desligamento |
        | resposta_rh       |  +-------------------+  +---------+ |    (JoinNode)     |
        | (LlmAgent+Runner) |  | Fan-out Padrão 4x |  | aprovar_| +---------+---------+
        +---------+---------+  | prov_email        |  |sensiveis|           |
                  |            | prov_github_padrao|  |(Request |           |
                  +------------+ prov_chat_padrao  |  |  Input) |           |
                               | prov_nuvem_padrao |  +----+----+           |
                               +---------+---------+       |                |
                                         |                 v                |
                                         |        +------------------+      |
                                         |        | provisionar_     |      |
                                         |        | sensiveis        |      |
                                         |        +--------+---------+      |
                                         |                 |                |
                                         +--------+--------+                |
                                                  v                         |
                                         +-----------------+                |
                                         |  join_admissao  |                |
                                         |   (JoinNode)    |                |
                                         +--------+--------+                |
                                                  |                         |
                                                  +------------+------------+
                                                               v
                                                    +---------------------+
                                                    |   concluir_pedido   |
                                                    |   (FunctionNode)    |
                                                    +---------------------+
```

### Componentes e Agentes

1. **Agente de Triagem (`esteira/agente.py`)**:
   - Instanciado via `criar_agente_triagem()` como um **`LlmAgent`** do Google ADK com `output_schema=ExtracaoPedido` e `output_key="extracao"`.
   - Executado pelo **`Runner`** do Google ADK (`AgenteTriagem._executar_llm_agent`) com `InMemorySessionService`, tanto para interpretar o pedido inicial (`interpretar_texto`) quanto para incorporar respostas do RH a perguntas de dado faltante (`incorporar_resposta`).
   - Valida times, gestores, cargos, níveis e colaboradores exclusivamente via servidor FastMCP (`ClienteMCPDiretorio` -> `http://localhost:8765/mcp`), gerando registro obrigatório em `var/diretorio-consultas.log`.
2. **Motor Determinístico de Política (`esteira/politica.py`)**:
   - Código puramente funcional em Python, sem dependência do LLM e sem importar nada de `nimbus/`.
   - Lê `dados/politica.json` e realiza a união determinística: `todos` + `por_time` + `por_nivel`, segregando acessos padrão vs. acessos sensíveis (`times_github: ["infraestrutura"]` e `papeis_nuvem: ["deploy-producao"]`).
3. **Orquestrador de Workflow (`esteira/workflow.py`)**:
   - Instancia o grafo **`Workflow`** em `OrquestradorEsteira._construir_workflow()` utilizando **`START`**, **`Edge`**, **`FunctionNode`** e **`JoinNode`**, empacotado em um **`App`** e executado pelo **`Runner`** com **`SqliteSessionService`**.
   - Usa **`RequestInput`** para suspender apenas o ramo que aguarda entrada humana (`solicitar_dado_faltante` no loop condicional de triagem e `aprovar_sensiveis` no ramo sensível da admissão). Enquanto `aprovar_sensiveis` aguarda o gestor, os quatro nós irmãos de provisionamento não-sensível executam até o fim em paralelo.
   - A retomada após reinício da API usa o `FunctionResponse` de `adk_request_input` enviado ao `Runner`, que recarrega os eventos do `SqliteSessionService`, avança rapidamente (fast-forward) todos os nós já concluídos sem reexecutá-los e prossegue até `join_admissao` e `concluir_pedido`.
4. **Cliente HTTP Resiliente (`esteira/cliente_sistemas.py`)**:
   - Encapsula as chamadas assíncronas por sistema e concorrentes aos serviços em `http://localhost:8100`.
   - Trata `503` (indisponibilidade) com backoff e `504` (`grava_e_falha`) com proteção anti-duplicação, registrando cada chamada na trilha de auditoria.
5. **Repositório Persistente (`esteira/repositorio.py`)**:
   - Banco de dados SQLite local (`var/esteira.db`) que persiste pedidos, pendências ativas/respondidas e trilha de auditoria cronológica, complementado pelo banco de sessões do ADK (`var/esteira_adk.db`).

---

## 2. Garantias

Abaixo estão os arquivos e trechos exatos de código que asseguram cada uma das 5 garantias do desafio sem depender das decisões do modelo de IA:

### Garantia 1: Quem decide acesso é a política
* **Arquivo**: `esteira/politica.py` (`calcular_acessos_completos` e `segregar_acessos`, linhas 20 a 97) e `esteira/workflow.py` (`_no_calcular_politica`, linhas 310 a 336).
* **Por que não depende do modelo**: O `LlmAgent` de triagem extrai apenas os parâmetros da pessoa (`tipo`, `pessoa`, `time`, `cargo`, `nivel`). O nó determinístico `calcular_politica` lê diretamente `dados/politica.json` e computa a união de `todos`, `por_time` e `por_nivel`. O modelo não escolhe, acrescenta nem remove acessos.

### Garantia 2: Nada sensível sem o gestor
* **Arquivo**: `esteira/workflow.py` (`_construir_workflow`, `_no_aprovar_sensiveis`, `_no_provisionar_sensiveis` e `responder_pendencia`, linhas 90 a 204, 366 a 423 e 488 a 526) e `esteira/repositorio.py` (`criar_pendencia`, `obter_pendencia_ativa` e `concluir_pendencia`, linhas 153 a 216).
* **Por que não depende do modelo**:
  1. A segregação de itens sensíveis vem exclusivamente da chave `sensiveis` de `dados/politica.json` em `esteira/politica.py`.
  2. No grafo `Workflow`, `calcular_politica` dispara em paralelo os 4 nós de provisionamento padrão e o nó `aprovar_sensiveis`. Quando `tem_sensiveis` é verdadeiro, `_no_aprovar_sensiveis` cria a pendência de aprovação com o gestor obtido via MCP e retorna `RequestInput`, pausando **apenas** o ramo sensível enquanto os 4 nós padrão concluem normalmente.
  3. O estado da sessão e dos nós concluídos é persistido pelo `SqliteSessionService` (`var/esteira_adk.db`), e as pendências/trilha em `var/esteira.db`, garantindo retomada exata após reinício da API sem reexecutar os acessos já criados.
  4. `_no_provisionar_sensiveis` só cria os acessos sensíveis quando recebe `{"aprovado": true}`. Respostas repetidas para a mesma pendência são rejeitadas com HTTP `409`.

### Garantia 3: Cada acesso acontece uma vez só
* **Arquivo**: `esteira/cliente_sistemas.py` (`criar_conta_email`, `adicionar_membro_github`, `adicionar_membro_chat`, `_verificar_papel_nuvem_existente` e `atribuir_papel_nuvem`, linhas 62 a 214).
* **Por que não depende do modelo**:
  - **Chat**: Envia `Idempotency-Key: f"{pedido_id}:{canal}:{email}"` (`cliente_sistemas.py`, linhas 134 a 149). Retentativas após `503`/`504` devolvem `200` (`ja_existia`) sem gerar efeito `duplicado`.
  - **Nuvem**: Em erro `504` (`grava_e_falha`), timeout ou antes de qualquer retentativa (`tentativa > 0`), `atribuir_papel_nuvem` consulta `GET /nuvem/papeis?email=...` (`_verificar_papel_nuvem_existente`, linhas 171 a 214). Se o papel já foi gravado, retorna sucesso sem repetir o `POST`.
  - **E-mail e GitHub**: E-mail trata `409 Conflict` como idempotente; GitHub trata `200` (`ja_era_membro`) como idempotente.

### Garantia 4: Os quatro sistemas em paralelo
* **Arquivo**: `esteira/workflow.py` (`_construir_workflow` com fan-out paralelo de `calcular_politica` para `provisionar_email`, `provisionar_github_padrao`, `provisionar_chat_padrao` e `provisionar_nuvem_padrao` convergindo em `JoinNode("join_admissao")`, linhas 106 a 192) e `esteira/cliente_sistemas.py` (linhas 243 a 291).
* **Por que não depende do modelo**:
  - O próprio motor do `Workflow` do Google ADK agenda os quatro nós de sistema simultaneamente como ramos paralelos do grafo, e o `JoinNode` aguarda a conclusão de todos os predecessores antes de acionar `concluir_pedido`.
  - Dentro de cada sistema com múltiplos itens (canais de chat, papéis de nuvem, times de GitHub), as chamadas também rodam concorrentemente via `asyncio.gather`, produzindo intervalos sobrepostos em `GET /admin/registro`.

### Garantia 5: Desligamento não deixa sobra
* **Arquivo**: `esteira/workflow.py` (`_no_validar_diretorio`, `_no_revogar_email`, `_no_revogar_github`, `_no_revogar_chat`, `_no_revogar_nuvem` e `JoinNode("join_desligamento")`, linhas 140 a 202 e 425 a 447) e `esteira/cliente_sistemas.py` (`revogar_email`, `revogar_github`, `revogar_chat` e `revogar_nuvem`, linhas 293 a 349).
* **Por que não depende do modelo**:
  - No desligamento, `validar_diretorio` roteia para `"desligamento"`, disparando em paralelo a revogação nos 4 sistemas: remoção da conta de e-mail, remoção de todos os times de GitHub e canais de chat definidos na política, e listagem (`GET /nuvem/papeis?email=...`) + exclusão de todas as atribuições ativas na nuvem.
  - Todas as chamadas retentam automaticamente diante de indisponibilidade (`503`/`504`) e operam estritamente sobre o e-mail/atribuições do colaborador desligado, sem afetar outros colaboradores.

---

## 3. Como Rodar

### Pré-requisitos
* Linux / macOS
* Python 3.12 ou superior
* [uv](https://github.com/astral-sh/uv) instalado

### Configuração do Ambiente

1. Clone o repositório e sincronize as dependências:
   ```bash
   uv sync
   ```

2. Configure o arquivo de variáveis de ambiente:
   ```bash
   cp .env.example .env
   ```
   Edite o `.env` e insira sua chave da API do Google AI Studio na variável `GEMINI_API_KEY`:
   ```dotenv
   GEMINI_API_KEY=sua_chave_do_google_ai_studio
   GEMINI_MODEL=gemini-3.1-flash-lite
   NIMBUS_SISTEMAS_URL=http://localhost:8100
   NIMBUS_MCP_URL=http://localhost:8765/mcp
   PORTA=8000
   ```

### Execução dos Serviços

Abra três terminais na raiz do projeto:

* **Terminal 1 — Sistemas Simulados (Porta 8100)**:
  ```bash
  uv run nimbus-sistemas
  ```

* **Terminal 2 — Diretório MCP (Porta 8765)**:
  ```bash
  uv run nimbus-diretorio
  ```

* **Terminal 3 — API da Esteira de Acessos (Porta 8000)**:
  ```bash
  uv run nimbus-esteira
  ```

---

## 4. Verificação e Testes

Para rodar os testes unitários e de integração do agente (`LlmAgent` + `Runner`), do grafo `Workflow` e dos sistemas simulados:
```bash
uv run pytest esteira/test_politica.py esteira/test_workflow_adk.py testes/test_sistemas.py
```

Para resetar os sistemas simulados e testar o verificador oficial:
```bash
# Reset dos sistemas simulados
curl -X POST http://localhost:8100/admin/reset

# Exemplo de verificação de colaborador
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```
