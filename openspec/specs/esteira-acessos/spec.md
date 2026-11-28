# esteira-acessos Specification

## Purpose
Provê uma esteira automatizada para processamento de admissões e desligamentos corporativos via Google ADK, garantindo interpretação em linguagem natural com MCP, cálculo determinístico de política, provisionamento paralelo e idempotente, aprovação humana para acessos sensíveis e auditoria persistente.

## Requirements

### Requirement: Interpretação de Pedidos e Consulta ao Diretório MCP
O sistema SHALL receber pedidos de admissão e desligamento em texto livre e consultar o diretório da empresa exclusivamente via servidor MCP em `http://localhost:8765/mcp` para validar times, gestores, cargos e níveis. O sistema não deve inferir dados ausentes nem aceitar termos que não existam no diretório.

#### Scenario: Pedido completo de admissão
- **WHEN** uma requisição `POST /pedidos` com texto de admissão contendo pessoa, time, cargo e nível válidos é recebida
- **THEN** o sistema extrai o pedido estruturado, gera o e-mail determinístico `primeiro.ultimo@nimbus.dev` e inicia o processamento sem pendência de dados

#### Scenario: Pedido incompleto gera pendência de dado faltante
- **WHEN** o texto do pedido omite time, cargo ou nível
- **THEN** o sistema retorna status `201`, define `situacao` como `aguardando_resposta`, preenche a `pendencia` com tipo `dado_faltante` e não cria nenhum acesso nos sistemas

#### Scenario: Time ou cargo inexistente gera pendência em vez de suposição
- **WHEN** uma resposta de pendência ou texto inicial cita um time ou cargo que não existe no diretório consultado via MCP
- **THEN** o sistema mantém a situação `aguardando_resposta`, devolve uma nova pendência de `dado_faltante` questionando o valor correto e não provisiona nenhum acesso

#### Scenario: Pedido de desligamento
- **WHEN** uma requisição de desligamento é recebida citando o nome ou e-mail de um colaborador
- **THEN** o sistema valida o colaborador no diretório via MCP e inicia o processo de revogação de acessos

### Requirement: Cálculo Determinístico de Política de Acessos
O sistema SHALL calcular os acessos de admissão exclusivamente em código a partir de `dados/politica.json`, somando os blocos `todos`, `por_time` e `por_nivel`. O modelo de IA não deve ter permissão para escolher, adicionar ou omitir acessos.

#### Scenario: Cálculo dos acessos da admissão
- **WHEN** os dados de time e nível são validados para a pessoa
- **THEN** o motor calcula a lista exata de acessos em e-mail, GitHub, canais de chat e papéis de nuvem conforme a política

#### Scenario: Segregação de acessos sensíveis
- **WHEN** os acessos calculados incluem itens listados no bloco `sensiveis` de `dados/politica.json`
- **THEN** o sistema separa os acessos em duas categorias: acessos padrão (não-sensíveis) e acessos sensíveis dependentes de aprovação

### Requirement: Aprovação Humana para Acessos Sensíveis
O sistema SHALL suspender exclusivamente o provisionamento de acessos sensíveis até que o gestor responsável pelo time aprove o pedido via API (`POST /pedidos/{id}/respostas`). A suspensão de acessos sensíveis não deve travar o provisionamento dos acessos não-sensíveis.

#### Scenario: Provisionamento não-sensível imediato e pendência de aprovação
- **WHEN** um pedido possui acessos sensíveis (ex: `infraestrutura` no GitHub ou `deploy-producao` na nuvem)
- **THEN** os acessos não-sensíveis são criados nos sistemas em paralelo, e o pedido entra em situação `aguardando_resposta` com pendência do tipo `aprovacao`, informando o gestor do time e os acessos sensíveis pendentes

#### Scenario: Aprovação pelo gestor do time
- **WHEN** a API recebe resposta com `{"aprovado": true}` para a pendência de aprovação
- **THEN** o sistema provisiona os acessos sensíveis pendentes e conclui o pedido com situação `concluido`

#### Scenario: Recusa pelo gestor do time
- **WHEN** a API recebe resposta com `{"aprovado": false}` para a pendência de aprovação
- **THEN** o sistema não cria os acessos sensíveis e conclui o pedido com situação `concluido` sem erros

#### Scenario: Sobrevivência e retomada após reinício da API
- **WHEN** o processo da API é encerrado e reiniciado enquanto um pedido está aguardando aprovação
- **THEN** a consulta `GET /pedidos/{id}` retorna a mesma pendência e uma resposta subsequente retoma o workflow com sucesso

#### Scenario: Resposta repetida rejeitada com conflito
- **WHEN** uma resposta é enviada para uma pendência já respondida ou inexistente
- **THEN** a API responde com status HTTP `409` e o estado do pedido não é alterado

### Requirement: Provisionamento Paralelo e Idempotência nos Sistemas
O sistema SHALL interagir com os quatro sistemas simulados concorrentemente em chamadas assíncronas paralelas e garantir que nenhuma chamada resulte no efeito `duplicado` no registro administrativo, mesmo sob falhas de indisponibilidade (`503`) e gravação com timeout (`504`).

#### Scenario: Provisionamento concorrente nos quatro sistemas
- **WHEN** a esteira dispara o provisionamento dos acessos
- **THEN** as requisições para E-mail, GitHub, Chat e Nuvem ocorrem em paralelo, apresentando intervalos de tempo sobrepostos no registro administrativo

#### Scenario: Resiliência no chat com Idempotency-Key
- **WHEN** um canal do chat é adicionado ou retentado após falha
- **THEN** a requisição inclui o cabeçalho `Idempotency-Key`, prevenindo qualquer registro com efeito `duplicado`

#### Scenario: Prevenção de duplicação na nuvem após falha 504
- **WHEN** uma requisição de atribuição de papel na nuvem falha com status 504 (`grava_e_falha`) ou timeout
- **THEN** o cliente consulta `GET /nuvem/papeis?email=...` antes de qualquer retentativa para evitar envio duplicado caso a atribuição tenha sido gravada

#### Scenario: Tolerância a 503 com retentativa
- **WHEN** um sistema responde temporariamente com erro 503 (`indisponivel`)
- **THEN** o cliente executa retentativas com backoff até o sucesso da operação

### Requirement: Desligamento Completo e Seguro
O sistema SHALL revogar todos os acessos existentes da pessoa em todos os quatro sistemas simulados durante o desligamento, sem deixar sobras e sem afetar nenhum outro colaborador ativo.

#### Scenario: Revogação total dos acessos nos quatro sistemas
- **WHEN** um pedido de desligamento é processado
- **THEN** a conta de e-mail é removida, a participação em todos os times do GitHub e canais do chat é cancelada e todas as atribuições na nuvem são deletadas

#### Scenario: Outros colaboradores permanecem inalterados
- **WHEN** um desligamento é executado
- **THEN** nenhum acesso de outros membros da organização é modificado

#### Scenario: Desligamento com sistema temporariamente indisponível
- **WHEN** um sistema apresenta indisponibilidade durante o desligamento
- **THEN** o fluxo retenta até a revogação ser confirmada com sucesso

### Requirement: Trilha de Auditoria e Contrato da API
O sistema SHALL registrar cronologicamente todas as etapas, pedidos estruturados, decisões humanas e chamadas HTTP com seus efeitos em banco de dados persistente, disponibilizando a trilha via `GET /pedidos/{id}/trilha`.

#### Scenario: Consulta da trilha de auditoria completa
- **WHEN** o endpoint `GET /pedidos/{id}/trilha` é consultado
- **THEN** retorna uma lista ordenada de eventos contendo horário, etapa e detalhes das interações e chamadas aos sistemas

#### Scenario: Trilha preservada após reinício
- **WHEN** a API é reiniciada após conclusões ou pausas de pedidos
- **THEN** a trilha de auditoria permanece disponível e inalterada
