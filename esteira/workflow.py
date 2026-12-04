"""Grafo do Workflow e Orquestrador da Esteira de Acessos com Google ADK.

Implementa o grafo oficial `Workflow` do Google ADK com:
- Triagem via `AgenteTriagem` (LlmAgent executado por Runner) e validação via MCP;
- Ciclo condicional HITL (`RequestInput`) para dados faltantes ou inexistentes no diretório;
- Cálculo determinístico de política de acessos em código a partir de `dados/politica.json`;
- Ramos paralelos no grafo para os 4 sistemas (e-mail, GitHub, chat e nuvem) + ramo sensível HITL (`RequestInput`), convergindo em `JoinNode`;
- Ramo paralelo de desligamento nos 4 sistemas convergindo em `JoinNode`;
- Execução via `App` + `Runner` com `SqliteSessionService` para sobrevivência e retomada após reinício da API;
- Integração com repositório SQLite e trilha de auditoria persistente.
"""

from pathlib import Path
import uuid
from typing import Any

from google.adk.agents.context import Context
from google.adk.apps import App
from google.adk.events import Event, RequestInput
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.adk.workflow import Edge, FunctionNode, JoinNode, START, Workflow
from google.genai import types

from esteira.agente import AgenteTriagem, ExtracaoPedido
from esteira.cliente_sistemas import ClienteSistemas
from esteira.modelos import DadosPedidoEstruturado, PedidoResposta
from esteira.politica import (
    calcular_acessos_completos,
    carregar_politica,
    segregar_acessos,
    serializar_acessos_em_lista,
)
from esteira.repositorio import Repositorio

APP_NAME_WORKFLOW = "esteira_acessos"
USER_ID_PADRAO = "rh"
REQUEST_INPUT_FUNCTION_NAME = "adk_request_input"


def _construir_resposta_request_input(
    interrupt_id: str,
    resposta: dict[str, Any],
) -> types.Content:
    """Constrói o Content com FunctionResponse compatível com RequestInput do Google ADK."""
    return types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=interrupt_id,
                    name=REQUEST_INPUT_FUNCTION_NAME,
                    response=resposta,
                )
            )
        ],
    )


class OrquestradorEsteira:
    """Orquestrador da esteira de acessos baseado no grafo `Workflow` + `Runner` do Google ADK."""

    def __init__(
        self,
        repositorio: Repositorio | None = None,
        agente: AgenteTriagem | None = None,
        cliente_sistemas: ClienteSistemas | None = None,
        session_db_path: Path | None = None,
    ):
        self.repositorio = repositorio or Repositorio()
        self.agente = agente or AgenteTriagem()
        self.cliente = cliente_sistemas or ClienteSistemas(repositorio=self.repositorio)
        self.politica = carregar_politica()

        caminho_sessoes = session_db_path or self.repositorio.caminho_banco.with_name(
            f"{self.repositorio.caminho_banco.stem}_adk.db"
        )
        caminho_sessoes.parent.mkdir(parents=True, exist_ok=True)
        self.session_db_path = caminho_sessoes

        self.session_service = SqliteSessionService(db_path=str(caminho_sessoes))
        self.workflow = self._construir_workflow()
        self.app = App(name=APP_NAME_WORKFLOW, root_agent=self.workflow)
        self.runner = Runner(
            app=self.app,
            session_service=self.session_service,
            auto_create_session=True,
        )

    def _construir_workflow(self) -> Workflow:
        """Instancia e valida o grafo `Workflow` do Google ADK usando os nós e arestas do framework."""
        no_interpretar = FunctionNode(
            func=self._no_interpretar_pedido,
            name="interpretar_pedido",
        )
        no_validar = FunctionNode(
            func=self._no_validar_diretorio,
            name="validar_diretorio",
        )
        no_solicitar_dado = FunctionNode(
            func=self._no_solicitar_dado_faltante,
            name="solicitar_dado_faltante",
            rerun_on_resume=False,
        )
        no_incorporar_resposta = FunctionNode(
            func=self._no_incorporar_resposta_rh,
            name="incorporar_resposta_rh",
        )

        # Nós de admissão (política determinística + 4 sistemas em paralelo + ramo sensível HITL)
        no_calcular_politica = FunctionNode(
            func=self._no_calcular_politica,
            name="calcular_politica",
        )
        no_prov_email = FunctionNode(
            func=self._no_provisionar_email,
            name="provisionar_email",
        )
        no_prov_github = FunctionNode(
            func=self._no_provisionar_github_padrao,
            name="provisionar_github_padrao",
        )
        no_prov_chat = FunctionNode(
            func=self._no_provisionar_chat_padrao,
            name="provisionar_chat_padrao",
        )
        no_prov_nuvem = FunctionNode(
            func=self._no_provisionar_nuvem_padrao,
            name="provisionar_nuvem_padrao",
        )
        no_aprovar_sensiveis = FunctionNode(
            func=self._no_aprovar_sensiveis,
            name="aprovar_sensiveis",
            rerun_on_resume=False,
        )
        no_prov_sensiveis = FunctionNode(
            func=self._no_provisionar_sensiveis,
            name="provisionar_sensiveis",
        )
        join_admissao = JoinNode(name="join_admissao")

        # Nós de desligamento (4 sistemas em paralelo + junção)
        no_rev_email = FunctionNode(
            func=self._no_revogar_email,
            name="revogar_email",
        )
        no_rev_github = FunctionNode(
            func=self._no_revogar_github,
            name="revogar_github",
        )
        no_rev_chat = FunctionNode(
            func=self._no_revogar_chat,
            name="revogar_chat",
        )
        no_rev_nuvem = FunctionNode(
            func=self._no_revogar_nuvem,
            name="revogar_nuvem",
        )
        join_desligamento = JoinNode(name="join_desligamento")

        # Nó terminal de conclusão e auditoria final
        no_concluir = FunctionNode(
            func=self._no_concluir_pedido,
            name="concluir_pedido",
        )

        return Workflow(
            name="esteira_acessos_workflow",
            description="Grafo de orquestração de admissões e desligamentos da Nimbus.",
            edges=[
                # Entrada e triagem
                Edge(from_node=START, to_node=no_interpretar),
                Edge(from_node=no_interpretar, to_node=no_validar),
                # Loop condicional HITL para dado faltante ou inválido
                Edge(from_node=no_validar, to_node=no_solicitar_dado, route="dado_faltante"),
                Edge(from_node=no_solicitar_dado, to_node=no_incorporar_resposta),
                Edge(from_node=no_incorporar_resposta, to_node=no_validar),
                # Ramo de admissão: política -> fan-out paralelo (4 sistemas + aprovação sensível) -> JoinNode
                Edge(from_node=no_validar, to_node=no_calcular_politica, route="admissao"),
                Edge(from_node=no_calcular_politica, to_node=no_prov_email),
                Edge(from_node=no_calcular_politica, to_node=no_prov_github),
                Edge(from_node=no_calcular_politica, to_node=no_prov_chat),
                Edge(from_node=no_calcular_politica, to_node=no_prov_nuvem),
                Edge(from_node=no_calcular_politica, to_node=no_aprovar_sensiveis),
                Edge(from_node=no_aprovar_sensiveis, to_node=no_prov_sensiveis),
                Edge(from_node=no_prov_email, to_node=join_admissao),
                Edge(from_node=no_prov_github, to_node=join_admissao),
                Edge(from_node=no_prov_chat, to_node=join_admissao),
                Edge(from_node=no_prov_nuvem, to_node=join_admissao),
                Edge(from_node=no_prov_sensiveis, to_node=join_admissao),
                Edge(from_node=join_admissao, to_node=no_concluir),
                # Ramo de desligamento: fan-out paralelo (4 sistemas) -> JoinNode
                Edge(from_node=no_validar, to_node=no_rev_email, route="desligamento"),
                Edge(from_node=no_validar, to_node=no_rev_github, route="desligamento"),
                Edge(from_node=no_validar, to_node=no_rev_chat, route="desligamento"),
                Edge(from_node=no_validar, to_node=no_rev_nuvem, route="desligamento"),
                Edge(from_node=no_rev_email, to_node=join_desligamento),
                Edge(from_node=no_rev_github, to_node=join_desligamento),
                Edge(from_node=no_rev_chat, to_node=join_desligamento),
                Edge(from_node=no_rev_nuvem, to_node=join_desligamento),
                Edge(from_node=join_desligamento, to_node=no_concluir),
            ],
        )

    # ------------------------------------------------------------------
    # NÓS DO GRAFO WORKFLOW
    # ------------------------------------------------------------------

    async def _no_interpretar_pedido(self, ctx: Context, node_input: str) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        texto = node_input or ctx.state.get("texto_original", "")
        extracao = await self.agente.interpretar_texto(texto)
        dados_extracao = extracao.model_dump()

        ctx.state["extracao"] = dados_extracao
        self.repositorio.adicionar_evento_trilha(pedido_id, "interpretacao_pedido", dados_extracao)
        return dados_extracao

    async def _no_validar_diretorio(self, ctx: Context) -> Event:
        pedido_id = ctx.state["pedido_id"]
        extracao = ExtracaoPedido.model_validate(ctx.state["extracao"])

        pedido_estruturado, pendencia_msg, metadata = await self.agente.validar_e_estruturar(extracao)

        if pendencia_msg:
            if extracao.pessoa and extracao.pessoa != "Pessoa Não Identificada":
                parcial = DadosPedidoEstruturado(
                    tipo=extracao.tipo,
                    pessoa=extracao.pessoa,
                    time=extracao.time,
                    cargo=extracao.cargo,
                    nivel=extracao.nivel,
                )
                self.repositorio.atualizar_pedido_estruturado(pedido_id, parcial)

            pendencia_info = {
                "campo": (metadata or {}).get("campo"),
                "mensagem": pendencia_msg,
            }
            ctx.state["pendencia_dado_faltante"] = pendencia_info
            return Event(
                output={"status": "dado_faltante", **pendencia_info},
                route="dado_faltante",
            )

        assert pedido_estruturado is not None
        dados_pedido = pedido_estruturado.model_dump()
        self.repositorio.atualizar_pedido_estruturado(pedido_id, pedido_estruturado)
        ctx.state["pedido_estruturado"] = dados_pedido
        ctx.state["metadata"] = metadata or {}

        if pedido_estruturado.tipo == "desligamento":
            self.repositorio.adicionar_evento_trilha(
                pedido_id,
                "inicio_desligamento",
                {"email": pedido_estruturado.email, "pessoa": pedido_estruturado.pessoa},
            )
            return Event(output=dados_pedido, route="desligamento")

        return Event(output=dados_pedido, route="admissao")

    async def _no_solicitar_dado_faltante(self, ctx: Context) -> RequestInput:
        pedido_id = ctx.state["pedido_id"]
        pend_info = ctx.state["pendencia_dado_faltante"]
        mensagem = pend_info["mensagem"]
        campo = pend_info.get("campo")

        pendencia_id = f"pend_{uuid.uuid4().hex[:8]}"
        self.repositorio.criar_pendencia(
            pendencia_id=pendencia_id,
            pedido_id=pedido_id,
            tipo="dado_faltante",
            mensagem=mensagem,
        )
        self.repositorio.atualizar_situacao(pedido_id, "aguardando_resposta")
        self.repositorio.adicionar_evento_trilha(
            pedido_id,
            "pendencia_criada",
            {"id": pendencia_id, "tipo": "dado_faltante", "mensagem": mensagem},
        )
        return RequestInput(
            interrupt_id=pendencia_id,
            message=mensagem,
            payload={"tipo": "dado_faltante", "campo": campo},
        )

    async def _no_incorporar_resposta_rh(self, ctx: Context, node_input: Any) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        extracao_atual = ExtracaoPedido.model_validate(ctx.state["extracao"])
        pend_info = ctx.state.get("pendencia_dado_faltante") or {}

        if isinstance(node_input, dict):
            texto_resp = str(node_input.get("texto", ""))
        else:
            texto_resp = str(node_input or "")

        nova_extracao = await self.agente.incorporar_resposta(
            extracao_atual=extracao_atual,
            campo_faltante=pend_info.get("campo"),
            pergunta=pend_info.get("mensagem", ""),
            resposta_texto=texto_resp,
        )
        dados_atualizados = nova_extracao.model_dump()
        ctx.state["extracao"] = dados_atualizados
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "atualizacao_extracao", dados_atualizados
        )
        return dados_atualizados

    async def _no_calcular_politica(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        pedido = DadosPedidoEstruturado.model_validate(ctx.state["pedido_estruturado"])
        assert pedido.time is not None and pedido.nivel is not None

        acessos_todos = calcular_acessos_completos(self.politica, pedido.time, pedido.nivel)
        acessos_padrao, acessos_sensiveis = segregar_acessos(self.politica, acessos_todos)
        tem_sensiveis = bool(
            acessos_sensiveis["times_github"]
            or acessos_sensiveis["papeis_nuvem"]
            or acessos_sensiveis["canais"]
        )

        ctx.state["acessos_padrao"] = acessos_padrao
        ctx.state["acessos_sensiveis"] = acessos_sensiveis
        ctx.state["tem_sensiveis"] = tem_sensiveis

        self.repositorio.adicionar_evento_trilha(
            pedido_id,
            "calculo_politica",
            {"acessos_padrao": acessos_padrao, "acessos_sensiveis": acessos_sensiveis},
        )
        return {
            "acessos_padrao": acessos_padrao,
            "acessos_sensiveis": acessos_sensiveis,
            "tem_sensiveis": tem_sensiveis,
        }

    async def _no_provisionar_email(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        acessos_padrao = ctx.state["acessos_padrao"]
        criados = await self.cliente.provisionar_email(pedido_id, email, acessos_padrao)
        return {"sistema": "email", "criados": criados}

    async def _no_provisionar_github_padrao(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        acessos_padrao = ctx.state["acessos_padrao"]
        criados = await self.cliente.provisionar_github(pedido_id, email, acessos_padrao)
        return {"sistema": "github", "criados": criados}

    async def _no_provisionar_chat_padrao(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        acessos_padrao = ctx.state["acessos_padrao"]
        criados = await self.cliente.provisionar_chat(pedido_id, email, acessos_padrao)
        return {"sistema": "chat", "criados": criados}

    async def _no_provisionar_nuvem_padrao(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        acessos_padrao = ctx.state["acessos_padrao"]
        criados = await self.cliente.provisionar_nuvem(pedido_id, email, acessos_padrao)
        return {"sistema": "nuvem", "criados": criados}

    async def _no_aprovar_sensiveis(self, ctx: Context) -> dict[str, Any] | RequestInput:
        if not ctx.state.get("tem_sensiveis"):
            return {"necessario": False, "aprovado": False}

        pedido_id = ctx.state["pedido_id"]
        metadata = ctx.state.get("metadata") or {}
        gestor_nome = metadata.get("gestor", "Gestor do Time")
        acessos_sensiveis = ctx.state["acessos_sensiveis"]
        lista_sensiveis = serializar_acessos_em_lista(acessos_sensiveis)
        mensagem = f"Aprovação de acessos sensíveis necessária pelo gestor {gestor_nome}"

        pendencia_id = f"pend_{uuid.uuid4().hex[:8]}"
        self.repositorio.criar_pendencia(
            pendencia_id=pendencia_id,
            pedido_id=pedido_id,
            tipo="aprovacao",
            mensagem=mensagem,
            gestor=gestor_nome,
            acessos_sensiveis=lista_sensiveis,
        )
        self.repositorio.atualizar_situacao(pedido_id, "aguardando_resposta")
        self.repositorio.adicionar_evento_trilha(
            pedido_id,
            "pendencia_criada",
            {
                "id": pendencia_id,
                "tipo": "aprovacao",
                "gestor": gestor_nome,
                "acessos_sensiveis": lista_sensiveis,
            },
        )
        return RequestInput(
            interrupt_id=pendencia_id,
            message=mensagem,
            payload={
                "tipo": "aprovacao",
                "gestor": gestor_nome,
                "acessos_sensiveis": lista_sensiveis,
            },
        )

    async def _no_provisionar_sensiveis(self, ctx: Context, node_input: Any) -> dict[str, Any]:
        if not ctx.state.get("tem_sensiveis"):
            return {"sistema": "sensiveis", "criados": [], "aprovado": None}

        aprovado = bool(node_input.get("aprovado", False)) if isinstance(node_input, dict) else False
        ctx.state["aprovacao_sensivel"] = aprovado

        criados: list[str] = []
        if aprovado:
            pedido_id = ctx.state["pedido_id"]
            email = ctx.state["pedido_estruturado"]["email"]
            acessos_sensiveis = ctx.state["acessos_sensiveis"]
            criados = await self.cliente.provisionar_acessos_paralelo(
                pedido_id, email, acessos_sensiveis
            )

        return {"sistema": "sensiveis", "criados": criados, "aprovado": aprovado}

    async def _no_revogar_email(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        revogados = await self.cliente.revogar_email(pedido_id, email)
        return {"sistema": "email", "revogados": revogados}

    async def _no_revogar_github(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        revogados = await self.cliente.revogar_github(pedido_id, email, self.politica)
        return {"sistema": "github", "revogados": revogados}

    async def _no_revogar_chat(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        revogados = await self.cliente.revogar_chat(pedido_id, email, self.politica)
        return {"sistema": "chat", "revogados": revogados}

    async def _no_revogar_nuvem(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        email = ctx.state["pedido_estruturado"]["email"]
        revogados = await self.cliente.revogar_nuvem(pedido_id, email)
        return {"sistema": "nuvem", "revogados": revogados}

    async def _no_concluir_pedido(self, ctx: Context) -> dict[str, Any]:
        pedido_id = ctx.state["pedido_id"]
        pedido = DadosPedidoEstruturado.model_validate(ctx.state["pedido_estruturado"])
        self.repositorio.atualizar_situacao(pedido_id, "concluido")

        detalhe: dict[str, Any] = {"tipo": pedido.tipo, "situacao": "concluido"}
        if ctx.state.get("tem_sensiveis"):
            detalhe["aprovado"] = ctx.state.get("aprovacao_sensivel")

        self.repositorio.adicionar_evento_trilha(pedido_id, "conclusao", detalhe)
        return {"pedido_id": pedido_id, **detalhe}

    # ------------------------------------------------------------------
    # PONTOS DE ENTRADA DA API (START / RESUME VIA RUNNER)
    # ------------------------------------------------------------------

    async def iniciar_pedido(self, texto: str) -> PedidoResposta:
        pedido_id = uuid.uuid4().hex[:12]
        self.repositorio.salvar_pedido(pedido_id, situacao="aguardando_resposta")
        self.repositorio.adicionar_evento_trilha(pedido_id, "recebimento_pedido", {"texto": texto})

        mensagem = types.Content(role="user", parts=[types.Part(text=texto)])
        try:
            async for _event in self.runner.run_async(
                user_id=USER_ID_PADRAO,
                session_id=pedido_id,
                new_message=mensagem,
                state_delta={"pedido_id": pedido_id, "texto_original": texto},
            ):
                pass
        except Exception as exc:
            self.repositorio.atualizar_situacao(pedido_id, "falhou")
            self.repositorio.adicionar_evento_trilha(pedido_id, "erro", {"mensagem": str(exc)})
            raise

        pedido = self.repositorio.obter_pedido(pedido_id)
        assert pedido is not None
        return pedido

    async def responder_pendencia(
        self,
        pedido_id: str,
        pendencia_id: str,
        resposta: dict[str, Any],
    ) -> PedidoResposta:
        pedido_atual = self.repositorio.obter_pedido(pedido_id)
        if not pedido_atual:
            raise KeyError(f"Pedido {pedido_id} não encontrado")

        pendencia_ativa = self.repositorio.obter_pendencia_ativa(pedido_id)
        if not pendencia_ativa or pendencia_ativa.id != pendencia_id:
            raise ValueError(
                f"Não existe pendência ativa com id {pendencia_id} no pedido {pedido_id}"
            )

        self.repositorio.adicionar_evento_trilha(
            pedido_id,
            "resposta_recebida",
            {"pendencia_id": pendencia_id, "resposta": resposta},
        )
        self.repositorio.concluir_pendencia(pedido_id, pendencia_id)

        resume_message = _construir_resposta_request_input(pendencia_id, resposta)
        try:
            async for _event in self.runner.run_async(
                user_id=USER_ID_PADRAO,
                session_id=pedido_id,
                new_message=resume_message,
            ):
                pass
        except Exception as exc:
            self.repositorio.atualizar_situacao(pedido_id, "falhou")
            self.repositorio.adicionar_evento_trilha(pedido_id, "erro", {"mensagem": str(exc)})
            raise

        pedido = self.repositorio.obter_pedido(pedido_id)
        assert pedido is not None
        return pedido
