# Acesso na Medida: A Esteira de Acessos da Nimbus

Este repositório contém a solução do desafio técnico de automação da esteira de acessos da Nimbus utilizando **Google ADK (>= 2.2.0)**, modelos Gemini e Python 3.12+ gerenciado por `uv`.

A solução recebe pedidos de admissão e desligamento em texto livre em português, consulta o diretório corporativo via **MCP**, calcula os acessos de forma puramente determinística baseada na política da empresa, orquestra provisionamentos concorrentes nos quatro sistemas simulados, suspende acessos sensíveis até aprovação do gestor e mantém uma trilha de auditoria persistente em SQLite.

---

## 1. Arquitetura

A arquitetura foi estruturada em torno do **Google ADK**, desacoplando a interpretação em linguagem natural da execução determinística de políticas de segurança.

```
                      +-----------------------------+
                      |      Pedido RH (Texto)      |
                      +-----------------------------+
                                     |
                                     v
                      +-----------------------------+
                      |      Agente de Triagem      |<======> [Servidor MCP]
                      |    (Gemini + Output Schema) |         http://localhost:8765/mcp
                      +-----------------------------+         (Times, Cargos, Niveis, Colabs)
                                     |
                     (Dados completos e válidos?)
                     /                             \
             [Não]  /                               \  [Sim]
                   v                                 v
        +--------------------+             +-----------------------+
        | HITL Dado Faltante |             |  Calculador Política  | <--- dados/politica.json
        | (Pergunta ao RH)   |             |  (Código 100% Puro)   |
        +--------------------+             +-----------------------+
                   |                                   |
            (Após resposta)                 +----------+----------+
                   |                        |                     |
                   +---> (reavalia)         v (Admissão)          v (Desligamento)
                                      [FORK ADMISSÃO]       [RAMO DESLIGAMENTO]
                                      /             \                |
              (Ramo Não-Sensíveis)   /               \ (Ramo Sensíveis)
                                    v                 v              v
               +-------------------------+     +------------------+  |
               | Provisionar Não-Sensív. |     | Tem sensíveis?   |  |
               |  (4 sistemas em //)     |     +--------+---------+  |
               +-------------------------+              |            |
                            |                    [Sim] / \ [Não]     |
                            |                         /   \          |
                            |                        v     \         |
                            |             +--------------+  \        |
                            |             | HITL Gestor  |   |       |
                            |             | (Aprovação)  |   |       |
                            |             +-------+------+   |       |
                            |                     |          |       |
                            |              (Aprovado?)       |       |
                            |              /       \         |       |
                            |      [Sim]  /         \ [Não]  |       |
                            |            v           v       |       |
                            |    +---------------+    \      |       |
                            |    | Prov. Sensív. |     |     |       |
                            |    | (GitHub/Nuvem)|     |     |       v
                            |    +-------+-------+     |   +-------------------+
                            |            |             |   | Revogação Total   |
                            |            |             |   |  (4 sistemas //)  |
                            \            /             /   +-------------------+
                             \          /             /              /
                              v        v             v              v
                           +-------------------------------------------+
                           |            JOIN / CONSOLIDAÇÃO            |
                           |          (Trilha e Estado Final)          |
                           +-------------------------------------------+
```

### Componentes e Agentes

1. **Agente de Triagem (`esteira/agente.py`)**:
   - Utiliza modelo Gemini via Google ADK / Google GenAI com esquema estruturado Pydantic (`ExtracaoPedido`).
   - Conecta-se ao servidor FastMCP do diretório (`http://localhost:8765/mcp`) para consultar times, gestores, cargos e colaboradores ativos.
   - Toda verificação gera evidência obrigatória em `var/diretorio-consultas.log`.
   - Se faltar qualquer informação necessária ou se for informado time/cargo inexistente, interrompe a esteira e emite pendência do tipo `dado_faltante`.
2. **Motor Determinístico de Política (`esteira/politica.py`)**:
   - Código puramente funcional em Python, sem dependência do LLM e sem importar nada de `nimbus/`.
   - Lê `dados/politica.json` e realiza a união determinística: `todos` + `por_time` + `por_nivel`.
   - Segrega com precisão acessos padrão versus acessos sensíveis definidos na política (`times_github: ["infraestrutura"]` e `papeis_nuvem: ["deploy-producao"]`).
3. **Orquestrador de Workflow (`esteira/workflow.py`)**:
   - Modela o grafo de bifurcação paralela: o ramo de acessos não-sensíveis é provisionado imediatamente, enquanto o ramo de acessos sensíveis aciona suspensão Human-in-the-Loop (`RequestInput`) aguardando o gestor.
   - No desligamento, orquestra o cancelamento simultâneo de acessos nos 4 sistemas.
4. **Cliente HTTP Resiliente (`esteira/cliente_sistemas.py`)**:
   - Encapsula as chamadas assíncronas concorrentes (`asyncio.gather`) aos sistemas em `http://localhost:8100`.
   - Implementa a máquina de estados contra falhas `503` (indisponibilidade) e `504` (`grava_e_falha`), garantindo zero duplicações.
5. **Repositório Persistente (`esteira/repositorio.py`)**:
   - Banco de dados SQLite local (`var/esteira.db`) que armazena atomicamente pedidos, pendências e eventos cronológicos da trilha de auditoria.

---

## 2. Garantias

Abaixo estão detalhados os arquivos e trechos exatos de código que asseguram cada uma das 5 garantias do desafio, sem depender do modelo de IA:

### Garantia 1: Quem decide acesso é a política
* **Arquivo**: `esteira/politica.py` (funções `calcular_acessos_completos` e `segregar_acessos`, linhas 23 a 89).
* **Por que não depende do modelo**: O modelo de IA extrai apenas os parâmetros da pessoa (`time`, `cargo`, `nivel`). A lista de acessos é computada em código puro lendo diretamente `dados/politica.json` e agregando os dicionários (`todos`, `por_time[time]`, `por_nivel[nivel]`). O modelo não possui ferramenta nem permissão para sugerir, adicionar ou remover acessos.

### Garantia 2: Nada sensível sem o gestor
* **Arquivo**: `esteira/workflow.py` (linhas 109 a 160) e `esteira/repositorio.py` (linhas 174 a 220).
* **Por que não depende do modelo**:
  1. A segregação de sensíveis é calculada via chave `sensiveis` de `dados/politica.json` em `esteira/politica.py`.
  2. Em `esteira/workflow.py`, se existirem itens sensíveis, os acessos não-sensíveis são despachados imediatamente no ramo paralelo (`await tarefa_padrao`), e o pedido entra obrigatoriamente no estado `aguardando_resposta` gerando uma pendência do tipo `aprovacao` com o nome do gestor obtido via MCP.
  3. Apenas quando a API recebe `POST /pedidos/{id}/respostas` com `{"aprovado": true}` os itens sensíveis são enviados aos sistemas. Se `{"aprovado": false}`, o pedido é concluído sem os sensíveis.
  4. O estado da pendência e os acessos já provisionados residem em SQLite, permitindo que a API seja reiniciada e retome o pedido sem perda de estado.

### Garantia 3: Cada acesso acontece uma vez só
* **Arquivo**: `esteira/cliente_sistemas.py` (linhas 100 a 190).
* **Por que não depende do modelo**:
  - **Chat**: Envia o cabeçalho HTTP `Idempotency-Key: f"{pedido_id}:{canal}:{email}"` (`cliente_sistemas.py`, linhas 103-108). Em qualquer retentativa após falha `503` ou `504`, o servidor simulado devolve status `200` com efeito `ja_existia`, impedindo efeito `duplicado`.
  - **Nuvem**: Diante de erro `504` (`grava_e_falha`) ou timeout, o método `atribuir_papel_nuvem` **obrigatoriamente executa `GET /nuvem/papeis?email=...` antes de qualquer nova tentativa** (`cliente_sistemas.py`, linhas 154-177). Se o papel já foi persistido durante o 504, o cliente reconhece o sucesso e **não executa um novo `POST`**, eliminando qualquer chamada com efeito `duplicado`.
  - **E-mail e GitHub**: E-mail aceita `409 Conflict` como sucesso idempotente; GitHub aceita `200` (`ja_era_membro`) como sucesso.

### Garantia 4: Os quatro sistemas em paralelo
* **Arquivo**: `esteira/cliente_sistemas.py` (função `provisionar_acessos_paralelo`, linhas 195 a 224).
* **Por que não depende do modelo**:
  - As tarefas de escrita nos 4 sistemas são agrupadas e disparadas concorrentemente com `asyncio.gather(*tarefas)`.
  - Como cada escrita no mock consome ~800ms, o registro em `GET /admin/registro` comprova os mesmos timestamps de início e fim sobrepostos entre GitHub, Chat, Nuvem e E-mail.

### Garantia 5: Desligamento não deixa sobra
* **Arquivo**: `esteira/cliente_sistemas.py` (função `revogar_todos_acessos_paralelo`, linhas 226 a 265) e `esteira/workflow.py` (linhas 87 a 100).
* **Por que não depende do modelo**:
  - A esteira consulta todos os papéis ativos na nuvem da pessoa (`GET /nuvem/papeis?email=...`) e envia `DELETE /nuvem/papeis/{id}` para cada atribuição.
  - Remove de todos os times do GitHub presentes na política, de todos os canais de chat e apaga a conta de e-mail.
  - Sob indisponibilidade (`503`), o cliente HTTP retenta até confirmação de status `204`/`404`. Nenhum acesso de outro colaborador é afetado.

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
   GEMINI_MODEL=gemini-2.5-flash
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

Para resetar os sistemas simulados e testar o verificador oficial:
```bash
# Reset dos sistemas simulados
curl -X POST http://localhost:8100/admin/reset

# Exemplo de verificação de colaborador
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```
