"""Grafo do Workflow e Orquestrador da Esteira de Acessos com Google ADK.

Implementa:
- Ramos paralelos para acessos não-sensíveis (imediato) e sensíveis (HITL);
- Tratamento de pendências humanas (dado_faltante e aprovacao);
- Ramo de desligamento com revogação total nos 4 sistemas;
- Integração com repositório SQLite e trilha de auditoria;
- Sobrevivência e retomada após reinício da API.
"""

import asyncio
import uuid
from typing import Any

from google.adk.workflow import Edge, FunctionNode, JoinNode, START, Workflow

from esteira.agente import AgenteTriagem, ExtracaoPedido, gerar_email, normalizar_texto
from esteira.cliente_sistemas import ClienteSistemas
from esteira.modelos import (
    DadosPedidoEstruturado,
    PedidoResposta,
    Pendencia,
    ResumoAcessos,
)
from esteira.politica import (
    calcular_acessos_completos,
    carregar_politica,
    segregar_acessos,
    serializar_acessos_em_lista,
)
from esteira.repositorio import Repositorio


class OrquestradorEsteira:
    def __init__(
        self,
        repositorio: Repositorio | None = None,
        agente: AgenteTriagem | None = None,
        cliente_sistemas: ClienteSistemas | None = None,
    ):
        self.repositorio = repositorio or Repositorio()
        self.agente = agente or AgenteTriagem()
        self.cliente = cliente_sistemas or ClienteSistemas(repositorio=self.repositorio)
        self.politica = carregar_politica()

    async def iniciar_pedido(self, texto: str) -> PedidoResposta:
        pedido_id = uuid.uuid4().hex[:12]
        self.repositorio.salvar_pedido(pedido_id, situacao="aguardando_resposta")
        self.repositorio.adicionar_evento_trilha(pedido_id, "recebimento_pedido", {"texto": texto})

        extracao = await self.agente.interpretar_texto(texto)
        self.repositorio.adicionar_evento_trilha(pedido_id, "interpretacao_pedido", extracao.model_dump())

        pedido_estruturado, pendencia_msg, metadata = await self.agente.validar_e_estruturar(extracao)

        if pendencia_msg:
            pendencia_id = f"pend_{uuid.uuid4().hex[:8]}"
            pendencia = self.repositorio.criar_pendencia(
                pendencia_id=pendencia_id,
                pedido_id=pedido_id,
                tipo="dado_faltante",
                mensagem=pendencia_msg,
            )
            self.repositorio.atualizar_situacao(pedido_id, "aguardando_resposta")
            self.repositorio.adicionar_evento_trilha(
                pedido_id,
                "pendencia_criada",
                {"id": pendencia_id, "tipo": "dado_faltante", "mensagem": pendencia_msg},
            )
            # Salvar extracao parcial se houver pessoa
            if extracao.pessoa and extracao.pessoa != "Pessoa Não Identificada":
                parcial = DadosPedidoEstruturado(
                    tipo=extracao.tipo,
                    pessoa=extracao.pessoa,
                    time=extracao.time,
                    cargo=extracao.cargo,
                    nivel=extracao.nivel,
                )
                self.repositorio.atualizar_pedido_estruturado(pedido_id, parcial)

            return self.repositorio.obter_pedido(pedido_id)  # type: ignore

        # Temos pedido estruturado completo
        assert pedido_estruturado is not None
        self.repositorio.atualizar_pedido_estruturado(pedido_id, pedido_estruturado)

        if pedido_estruturado.tipo == "desligamento":
            return await self._executar_desligamento(pedido_id, pedido_estruturado)

        return await self._executar_admissao(pedido_id, pedido_estruturado, metadata or {})

    async def _executar_desligamento(
        self,
        pedido_id: str,
        pedido: DadosPedidoEstruturado,
    ) -> PedidoResposta:
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "inicio_desligamento", {"email": pedido.email, "pessoa": pedido.pessoa}
        )
        assert pedido.email is not None
        await self.cliente.revogar_todos_acessos_paralelo(pedido_id, pedido.email, self.politica)
        self.repositorio.atualizar_situacao(pedido_id, "concluido")
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "conclusao", {"tipo": "desligamento", "situacao": "concluido"}
        )
        return self.repositorio.obter_pedido(pedido_id)  # type: ignore

    async def _executar_admissao(
        self,
        pedido_id: str,
        pedido: DadosPedidoEstruturado,
        metadata: dict[str, Any],
    ) -> PedidoResposta:
        assert pedido.time is not None and pedido.nivel is not None and pedido.email is not None
        acessos_todos = calcular_acessos_completos(self.politica, pedido.time, pedido.nivel)
        acessos_padrao, acessos_sensiveis = segregar_acessos(self.politica, acessos_todos)

        self.repositorio.adicionar_evento_trilha(
            pedido_id,
            "calculo_politica",
            {"acessos_padrao": acessos_padrao, "acessos_sensiveis": acessos_sensiveis},
        )

        tem_sensiveis = bool(acessos_sensiveis["times_github"] or acessos_sensiveis["papeis_nuvem"])

        # RAMO PARALELO NÃO-SENSÍVEL: executa imediatamente
        tarefa_padrao = asyncio.create_task(
            self.cliente.provisionar_acessos_paralelo(pedido_id, pedido.email, acessos_padrao)
        )

        if tem_sensiveis:
            # Aguarda a criação dos acessos não-sensíveis para garantir que já existam no sistema
            await tarefa_padrao

            # RAMO SENSÍVEL: suspende e cria pendência para o gestor
            pendencia_id = f"pend_{uuid.uuid4().hex[:8]}"
            gestor_nome = metadata.get("gestor", "Gestor do Time")
            lista_sensiveis = serializar_acessos_em_lista(acessos_sensiveis)

            self.repositorio.criar_pendencia(
                pendencia_id=pendencia_id,
                pedido_id=pedido_id,
                tipo="aprovacao",
                mensagem=f"Aprovação de acessos sensíveis necessária pelo gestor {gestor_nome}",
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
            return self.repositorio.obter_pedido(pedido_id)  # type: ignore

        # Sem itens sensíveis: aguarda ramo padrão e conclui
        await tarefa_padrao
        self.repositorio.atualizar_situacao(pedido_id, "concluido")
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "conclusao", {"tipo": "admissao", "situacao": "concluido"}
        )
        return self.repositorio.obter_pedido(pedido_id)  # type: ignore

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
            raise ValueError(f"Não existe pendência ativa com id {pendencia_id} no pedido {pedido_id}")

        self.repositorio.adicionar_evento_trilha(
            pedido_id, "resposta_recebida", {"pendencia_id": pendencia_id, "resposta": resposta}
        )
        self.repositorio.concluir_pendencia(pedido_id, pendencia_id)

        if pendencia_ativa.tipo == "dado_faltante":
            return await self._tratar_resposta_dado_faltante(pedido_id, pedido_atual, resposta)

        if pendencia_ativa.tipo == "aprovacao":
            return await self._tratar_resposta_aprovacao(pedido_id, pedido_atual, pendencia_ativa, resposta)

        return self.repositorio.obter_pedido(pedido_id)  # type: ignore

    async def _tratar_resposta_dado_faltante(
        self,
        pedido_id: str,
        pedido_atual: PedidoResposta,
        resposta: dict[str, Any],
    ) -> PedidoResposta:
        texto_resp = resposta.get("texto", "")
        t_norm = normalizar_texto(texto_resp)

        # Atualiza dados existentes
        dados = pedido_atual.pedido
        time = dados.time if dados else None
        cargo = dados.cargo if dados else None
        nivel = dados.nivel if dados else None
        pessoa = dados.pessoa if dados else "Colaborador"

        # Verificar se a resposta informa o time
        # Ex: "É do time de Dados", "É do time Jurídico", "Pagamentos"
        time_candidato = None
        match_time = None
        for termo in ["time de ", "time "]:
            if termo in t_norm:
                time_candidato = t_norm.split(termo)[-1].strip(" .")
                break
        if not time_candidato:
            time_candidato = texto_resp.strip()

        # Validação do time via MCP
        time_res = await self.agente.mcp.consultar_time(time_candidato)
        if not time_res.get("encontrado"):
            nova_pend_id = f"pend_{uuid.uuid4().hex[:8]}"
            nova_msg = f"O time '{time_candidato}' não existe no diretório. Qual é o time correto?"
            self.repositorio.criar_pendencia(
                nova_pend_id, pedido_id, "dado_faltante", nova_msg
            )
            self.repositorio.atualizar_situacao(pedido_id, "aguardando_resposta")
            self.repositorio.adicionar_evento_trilha(
                pedido_id, "pendencia_criada", {"id": nova_pend_id, "tipo": "dado_faltante", "mensagem": nova_msg}
            )
            return self.repositorio.obter_pedido(pedido_id)  # type: ignore

        # Time validado com sucesso!
        time = time_res["id"]
        gestor = time_res.get("gestor", {})
        metadata = {"gestor": gestor.get("nome"), "time_nome": time_res.get("nome")}

        email = gerar_email(pessoa)
        pedido_completo = DadosPedidoEstruturado(
            tipo="admissao",
            pessoa=pessoa,
            email=email,
            time=time,
            cargo=cargo,
            nivel=nivel,
        )
        self.repositorio.atualizar_pedido_estruturado(pedido_id, pedido_completo)

        # Continua a admissão
        return await self._executar_admissao(pedido_id, pedido_completo, metadata)

    async def _tratar_resposta_aprovacao(
        self,
        pedido_id: str,
        pedido_atual: PedidoResposta,
        pendencia: Pendencia,
        resposta: dict[str, Any],
    ) -> PedidoResposta:
        aprovado = bool(resposta.get("aprovado", False))
        assert pedido_atual.pedido is not None and pedido_atual.pedido.email is not None

        if aprovado:
            # Reconstroi os acessos sensíveis da política
            acessos_todos = calcular_acessos_completos(
                self.politica, pedido_atual.pedido.time, pedido_atual.pedido.nivel  # type: ignore
            )
            _, acessos_sensiveis = segregar_acessos(self.politica, acessos_todos)

            # Provisiona acessos sensíveis
            await self.cliente.provisionar_acessos_paralelo(
                pedido_id, pedido_atual.pedido.email, acessos_sensiveis
            )

        self.repositorio.atualizar_situacao(pedido_id, "concluido")
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "conclusao", {"tipo": "aprovacao_sensivel", "aprovado": aprovado, "situacao": "concluido"}
        )
        return self.repositorio.obter_pedido(pedido_id)  # type: ignore
