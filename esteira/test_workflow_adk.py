"""Testes do agente de triagem (LlmAgent + Runner) e da orquestração no grafo Workflow do Google ADK."""

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.workflow import JoinNode, Workflow
from google.genai import types

from esteira.agente import AgenteTriagem, ExtracaoPedido
from esteira.repositorio import Repositorio
from esteira.workflow import OrquestradorEsteira


class FakeGeminiLlm(BaseLlm):
    """LLM determinístico para exercitar o LlmAgent real executado via Runner sem rede externa."""

    respostas: list[dict[str, Any]]
    chamadas: list[str] = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        ultimo_texto = ""
        for content in llm_request.contents or []:
            if content.parts:
                for p in content.parts:
                    if p.text:
                        ultimo_texto = p.text
        self.chamadas.append(ultimo_texto)
        payload = self.respostas.pop(0)
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(payload, ensure_ascii=False))],
            ),
            partial=False,
        )


class FakeMCPDiretorio:
    """Simula as ferramentas do servidor MCP de diretório sem importar nimbus/."""

    def __init__(self) -> None:
        self.consultas: list[tuple[str, Any]] = []
        self._times = {
            "pagamentos": {
                "encontrado": True,
                "id": "pagamentos",
                "nome": "Pagamentos",
                "gestor": {"id": "g1", "nome": "Helena Braga", "email": "helena.braga@nimbus.dev"},
            },
            "risco": {
                "encontrado": True,
                "id": "risco",
                "nome": "Risco",
                "gestor": {"id": "g2", "nome": "Otávio Lins", "email": "otavio.lins@nimbus.dev"},
            },
            "plataforma": {
                "encontrado": True,
                "id": "plataforma",
                "nome": "Plataforma",
                "gestor": {"id": "g3", "nome": "Sofia Arantes", "email": "sofia.arantes@nimbus.dev"},
            },
            "dados": {
                "encontrado": True,
                "id": "dados",
                "nome": "Dados",
                "gestor": {"id": "g4", "nome": "Caio Ferraz", "email": "caio.ferraz@nimbus.dev"},
            },
        }
        self._colaboradores = {
            "marcos vieira": {
                "encontrado": True,
                "id": "c1",
                "nome": "Marcos Vieira",
                "email": "marcos.vieira@nimbus.dev",
                "time": "pagamentos",
                "cargo": "engenheiro-de-software",
                "nivel": "senior",
            }
        }

    async def consultar_time(self, nome_ou_id: str) -> dict[str, Any]:
        self.consultas.append(("consultar_time", nome_ou_id))
        chave = nome_ou_id.strip().lower()
        return self._times.get(chave, {"encontrado": False})

    async def listar_cargos(self) -> dict[str, Any]:
        self.consultas.append(("listar_cargos", {}))
        return {
            "cargos": [
                {"id": "engenheiro-de-software", "nome": "Engenheiro de software"},
                {"id": "engenheiro-de-dados", "nome": "Engenheiro de dados"},
                {"id": "analista-de-produto", "nome": "Analista de produto"},
            ],
            "niveis": ["junior", "pleno", "senior"],
        }

    async def consultar_colaborador(self, nome_ou_email: str) -> dict[str, Any]:
        self.consultas.append(("consultar_colaborador", nome_ou_email))
        chave = nome_ou_email.strip().lower()
        return self._colaboradores.get(chave, {"encontrado": False})


class FakeClienteSistemas:
    """Registra timestamps e acessos provisionados/revogados para verificar paralelismo e não-reexecução."""

    def __init__(self, repositorio: Repositorio, atraso: float = 0.08) -> None:
        self.repositorio = repositorio
        self.atraso = atraso
        self.intervalos: list[tuple[str, float, float]] = []
        self.chamadas_criacao: list[tuple[str, str]] = []
        self.chamadas_revogacao: list[tuple[str, str]] = []

    async def _simular(self, sistema: str) -> None:
        inicio = time.monotonic()
        await asyncio.sleep(self.atraso)
        fim = time.monotonic()
        self.intervalos.append((sistema, inicio, fim))

    async def provisionar_email(self, pedido_id: str, email: str, acessos: dict[str, Any]) -> list[str]:
        if not acessos.get("email"):
            return []
        await self._simular("email")
        item = f"email:{email}"
        self.chamadas_criacao.append(("email", item))
        self.repositorio.registrar_acessos_criados(pedido_id, [item])
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "chamada_sistema", {"sistema": "email", "operacao": "criar_conta", "status": 201}
        )
        return [item]

    async def provisionar_github(self, pedido_id: str, email: str, acessos: dict[str, Any]) -> list[str]:
        times = acessos.get("times_github", [])
        if not times:
            return []
        await self._simular("github")
        itens = [f"github:{t}" for t in times]
        for item in itens:
            self.chamadas_criacao.append(("github", item))
        self.repositorio.registrar_acessos_criados(pedido_id, itens)
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "chamada_sistema", {"sistema": "github", "operacao": "adicionar_membro", "status": 200}
        )
        return itens

    async def provisionar_chat(self, pedido_id: str, email: str, acessos: dict[str, Any]) -> list[str]:
        canais = acessos.get("canais", [])
        if not canais:
            return []
        await self._simular("chat")
        itens = [f"chat:{c}" for c in canais]
        for item in itens:
            self.chamadas_criacao.append(("chat", item))
        self.repositorio.registrar_acessos_criados(pedido_id, itens)
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "chamada_sistema", {"sistema": "chat", "operacao": "adicionar_membro", "status": 201}
        )
        return itens

    async def provisionar_nuvem(self, pedido_id: str, email: str, acessos: dict[str, Any]) -> list[str]:
        papeis = acessos.get("papeis_nuvem", [])
        if not papeis:
            return []
        await self._simular("nuvem")
        itens = [f"nuvem:{p}" for p in papeis]
        for item in itens:
            self.chamadas_criacao.append(("nuvem", item))
        self.repositorio.registrar_acessos_criados(pedido_id, itens)
        self.repositorio.adicionar_evento_trilha(
            pedido_id, "chamada_sistema", {"sistema": "nuvem", "operacao": "atribuir_papel", "status": 201}
        )
        return itens

    async def provisionar_acessos_paralelo(
        self, pedido_id: str, email: str, acessos: dict[str, Any]
    ) -> list[str]:
        resultados = await asyncio.gather(
            self.provisionar_email(pedido_id, email, acessos),
            self.provisionar_github(pedido_id, email, acessos),
            self.provisionar_chat(pedido_id, email, acessos),
            self.provisionar_nuvem(pedido_id, email, acessos),
        )
        return [item for lista in resultados for item in lista]

    async def revogar_email(self, pedido_id: str, email: str) -> list[str]:
        await self._simular("email")
        item = f"email:{email}"
        self.chamadas_revogacao.append(("email", item))
        self.repositorio.registrar_acessos_revogados(pedido_id, [item])
        return [item]

    async def revogar_github(self, pedido_id: str, email: str, politica: dict[str, Any]) -> list[str]:
        await self._simular("github")
        itens = ["github:pagamentos", "github:risco", "github:plataforma", "github:infraestrutura", "github:dados"]
        for item in itens:
            self.chamadas_revogacao.append(("github", item))
        self.repositorio.registrar_acessos_revogados(pedido_id, itens)
        return itens

    async def revogar_chat(self, pedido_id: str, email: str, politica: dict[str, Any]) -> list[str]:
        await self._simular("chat")
        itens = ["chat:geral", "chat:avisos", "chat:pagamentos", "chat:risco", "chat:plataforma", "chat:dados"]
        for item in itens:
            self.chamadas_revogacao.append(("chat", item))
        self.repositorio.registrar_acessos_revogados(pedido_id, itens)
        return itens

    async def revogar_nuvem(self, pedido_id: str, email: str) -> list[str]:
        await self._simular("nuvem")
        itens = ["nuvem:leitura-basica", "nuvem:deploy-producao"]
        for item in itens:
            self.chamadas_revogacao.append(("nuvem", item))
        self.repositorio.registrar_acessos_revogados(pedido_id, itens)
        return itens


def _ha_sobreposicao(intervalos: list[tuple[str, float, float]]) -> bool:
    for i, (s1, a1, b1) in enumerate(intervalos):
        for s2, a2, b2 in intervalos[i + 1 :]:
            if s1 != s2 and a1 < b2 and a2 < b1:
                return True
    return False


def test_componentes_adk_instanciados(tmp_path: Path) -> None:
    """Confirma que AgenteTriagem usa LlmAgent + Runner e OrquestradorEsteira instancia Workflow com JoinNode."""
    fake_llm = FakeGeminiLlm(model="fake-gemini", respostas=[])
    agente = AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=fake_llm)  # type: ignore[arg-type]
    assert isinstance(agente.agent, LlmAgent)
    assert isinstance(agente.runner, Runner)
    assert agente.agent.output_schema is ExtracaoPedido

    repo = Repositorio(caminho_banco=tmp_path / "esteira.db")
    orq = OrquestradorEsteira(repositorio=repo, agente=agente)
    assert isinstance(orq.workflow, Workflow)
    assert isinstance(orq.runner, Runner)
    assert orq.workflow.graph is not None
    join_nodes = [n for n in orq.workflow.graph.nodes if isinstance(n, JoinNode)]
    assert {n.name for n in join_nodes} == {"join_admissao", "join_desligamento"}


def test_admissao_completa_paralela_via_workflow(tmp_path: Path) -> None:
    async def _run() -> None:
        fake_llm = FakeGeminiLlm(
            model="fake-gemini",
            respostas=[
                {
                    "tipo": "admissao",
                    "pessoa": "Carla Mendes",
                    "time": "Risco",
                    "cargo": "engenheiro-de-software",
                    "nivel": "pleno",
                }
            ],
        )
        repo = Repositorio(caminho_banco=tmp_path / "esteira.db")
        mcp = FakeMCPDiretorio()
        agente = AgenteTriagem(mcp_client=mcp, model=fake_llm)  # type: ignore[arg-type]
        cliente = FakeClienteSistemas(repositorio=repo, atraso=0.08)
        orq = OrquestradorEsteira(repositorio=repo, agente=agente, cliente_sistemas=cliente)  # type: ignore[arg-type]

        resp = await orq.iniciar_pedido(
            "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."
        )

        assert resp.situacao == "concluido"
        assert resp.pendencia is None
        assert resp.pedido is not None
        assert resp.pedido.email == "carla.mendes@nimbus.dev"
        assert resp.pedido.time == "risco"
        assert len(fake_llm.chamadas) == 1
        assert _ha_sobreposicao(cliente.intervalos), f"Esperava sobreposição paralela: {cliente.intervalos}"
        assert "email:carla.mendes@nimbus.dev" in resp.acessos.criados
        assert "github:risco" in resp.acessos.criados
        assert "chat:risco" in resp.acessos.criados
        assert "nuvem:deploy-homolog" in resp.acessos.criados

    asyncio.run(_run())


def test_dado_faltante_e_time_invalido_em_loop_hitl(tmp_path: Path) -> None:
    async def _run() -> None:
        fake_llm = FakeGeminiLlm(
            model="fake-gemini",
            respostas=[
                {
                    "tipo": "admissao",
                    "pessoa": "Rodrigo Salles",
                    "time": None,
                    "cargo": "analista-de-produto",
                    "nivel": "pleno",
                },
                {
                    "tipo": "admissao",
                    "pessoa": "Rodrigo Salles",
                    "time": "Jurídico",
                    "cargo": "analista-de-produto",
                    "nivel": "pleno",
                },
                {
                    "tipo": "admissao",
                    "pessoa": "Rodrigo Salles",
                    "time": "Dados",
                    "cargo": "analista-de-produto",
                    "nivel": "pleno",
                },
            ],
        )
        repo = Repositorio(caminho_banco=tmp_path / "esteira.db")
        mcp = FakeMCPDiretorio()
        agente = AgenteTriagem(mcp_client=mcp, model=fake_llm)  # type: ignore[arg-type]
        cliente = FakeClienteSistemas(repositorio=repo, atraso=0.05)
        orq = OrquestradorEsteira(repositorio=repo, agente=agente, cliente_sistemas=cliente)  # type: ignore[arg-type]

        # 1. Pedido sem time -> aguarda resposta e não cria nada
        p1 = await orq.iniciar_pedido(
            "Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem."
        )
        assert p1.situacao == "aguardando_resposta"
        assert p1.pendencia is not None
        assert p1.pendencia.tipo == "dado_faltante"
        assert cliente.chamadas_criacao == []

        # 2. Resposta com time inexistente -> nova pendência e nada criado
        p2 = await orq.responder_pendencia(
            p1.pedido_id, p1.pendencia.id, {"texto": "É do time Jurídico"}
        )
        assert p2.situacao == "aguardando_resposta"
        assert p2.pendencia is not None
        assert p2.pendencia.tipo == "dado_faltante"
        assert p2.pendencia.id != p1.pendencia.id
        assert cliente.chamadas_criacao == []

        # 3. Resposta com time válido -> conclui e provisiona
        p3 = await orq.responder_pendencia(
            p1.pedido_id, p2.pendencia.id, {"texto": "É do time de Dados"}
        )
        assert p3.situacao == "concluido"
        assert p3.pendencia is None
        assert p3.pedido is not None
        assert p3.pedido.time == "dados"
        assert "github:dados" in p3.acessos.criados
        assert "nuvem:dados-leitura" in p3.acessos.criados

    asyncio.run(_run())


def test_aprovacao_sensivel_sobrevive_reinicio_sem_reexecutar_padrao(tmp_path: Path) -> None:
    async def _run() -> None:
        db_path = tmp_path / "esteira.db"
        fake_llm_1 = FakeGeminiLlm(
            model="fake-gemini",
            respostas=[
                {
                    "tipo": "admissao",
                    "pessoa": "Tiago Prado",
                    "time": "Plataforma",
                    "cargo": "engenheiro-de-software",
                    "nivel": "senior",
                }
            ],
        )
        repo1 = Repositorio(caminho_banco=db_path)
        cliente1 = FakeClienteSistemas(repositorio=repo1, atraso=0.05)
        orq1 = OrquestradorEsteira(
            repositorio=repo1,
            agente=AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=fake_llm_1),  # type: ignore[arg-type]
            cliente_sistemas=cliente1,  # type: ignore[arg-type]
        )

        # 1. Inicia pedido com itens sensíveis: padrão já provisionado, sensíveis aguardando Sofia Arantes
        p1 = await orq1.iniciar_pedido(
            "Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma."
        )
        assert p1.situacao == "aguardando_resposta"
        assert p1.pendencia is not None
        assert p1.pendencia.tipo == "aprovacao"
        assert p1.pendencia.gestor == "Sofia Arantes"
        assert "email:tiago.prado@nimbus.dev" in p1.acessos.criados
        assert "github:plataforma" in p1.acessos.criados
        assert "github:infraestrutura" not in p1.acessos.criados
        assert "nuvem:deploy-producao" not in p1.acessos.criados

        # 2. Simula reinício completo da API: novas instâncias de Repositorio, Orquestrador, Runner e SqliteSessionService
        repo2 = Repositorio(caminho_banco=db_path)
        cliente2 = FakeClienteSistemas(repositorio=repo2, atraso=0.05)
        fake_llm_2 = FakeGeminiLlm(model="fake-gemini", respostas=[])  # não pode chamar LLM no resume!
        orq2 = OrquestradorEsteira(
            repositorio=repo2,
            agente=AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=fake_llm_2),  # type: ignore[arg-type]
            cliente_sistemas=cliente2,  # type: ignore[arg-type]
        )

        p_apos_reinicio = repo2.obter_pedido(p1.pedido_id)
        assert p_apos_reinicio is not None
        assert p_apos_reinicio.pendencia is not None
        assert p_apos_reinicio.pendencia.id == p1.pendencia.id

        # 3. Gestora aprova após reinício
        p2 = await orq2.responder_pendencia(
            p1.pedido_id, p1.pendencia.id, {"aprovado": True}
        )
        assert p2.situacao == "concluido"
        assert p2.pendencia is None
        assert "github:infraestrutura" in p2.acessos.criados
        assert "nuvem:deploy-producao" in p2.acessos.criados
        # Confirma que os nós padrão foram fast-forwarded pelo ADK e NÃO reexecutados após reinício!
        assert sorted(cliente2.chamadas_criacao) == [
            ("github", "github:infraestrutura"),
            ("nuvem", "nuvem:deploy-producao"),
        ]
        assert fake_llm_2.chamadas == []

        # 4. Responder novamente a mesma pendência gera ValueError (HTTP 409)
        with pytest.raises(ValueError):
            await orq2.responder_pendencia(
                p1.pedido_id, p1.pendencia.id, {"aprovado": True}
            )

        # 5. Trilha persistida traz extração, pendência, resposta, chamadas e conclusão
        etapas = [e.etapa for e in repo2.listar_trilha(p1.pedido_id)]
        assert "interpretacao_pedido" in etapas
        assert "pendencia_criada" in etapas
        assert "resposta_recebida" in etapas
        assert "chamada_sistema" in etapas
        assert "conclusao" in etapas

    asyncio.run(_run())


def test_recusa_sensivel_conclui_sem_sensiveis(tmp_path: Path) -> None:
    async def _run() -> None:
        fake_llm = FakeGeminiLlm(
            model="fake-gemini",
            respostas=[
                {
                    "tipo": "admissao",
                    "pessoa": "Beatriz Nunes",
                    "time": "Plataforma",
                    "cargo": "engenheiro-de-software",
                    "nivel": "senior",
                }
            ],
        )
        repo = Repositorio(caminho_banco=tmp_path / "esteira.db")
        cliente = FakeClienteSistemas(repositorio=repo, atraso=0.04)
        orq = OrquestradorEsteira(
            repositorio=repo,
            agente=AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=fake_llm),  # type: ignore[arg-type]
            cliente_sistemas=cliente,  # type: ignore[arg-type]
        )

        p1 = await orq.iniciar_pedido(
            "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma."
        )
        assert p1.situacao == "aguardando_resposta"
        assert p1.pendencia is not None
        assert p1.pendencia.gestor == "Sofia Arantes"

        p2 = await orq.responder_pendencia(
            p1.pedido_id, p1.pendencia.id, {"aprovado": False}
        )
        assert p2.situacao == "concluido"
        assert p2.pendencia is None
        assert "github:plataforma" in p2.acessos.criados
        assert "github:infraestrutura" not in p2.acessos.criados
        assert "nuvem:deploy-producao" not in p2.acessos.criados

    asyncio.run(_run())


def test_desligamento_paralelo_via_workflow(tmp_path: Path) -> None:
    async def _run() -> None:
        fake_llm = FakeGeminiLlm(
            model="fake-gemini",
            respostas=[
                {
                    "tipo": "desligamento",
                    "pessoa": "Marcos Vieira",
                    "time": None,
                    "cargo": None,
                    "nivel": None,
                }
            ],
        )
        repo = Repositorio(caminho_banco=tmp_path / "esteira.db")
        cliente = FakeClienteSistemas(repositorio=repo, atraso=0.08)
        orq = OrquestradorEsteira(
            repositorio=repo,
            agente=AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=fake_llm),  # type: ignore[arg-type]
            cliente_sistemas=cliente,  # type: ignore[arg-type]
        )

        resp = await orq.iniciar_pedido("Desligamento do Marcos Vieira, último dia 30/04.")
        assert resp.situacao == "concluido"
        assert resp.pendencia is None
        assert _ha_sobreposicao(cliente.intervalos), f"Esperava sobreposição paralela: {cliente.intervalos}"
        assert "email:marcos.vieira@nimbus.dev" in resp.acessos.revogados
        assert "github:infraestrutura" in resp.acessos.revogados
        assert "chat:geral" in resp.acessos.revogados
        assert "nuvem:deploy-producao" in resp.acessos.revogados

    asyncio.run(_run())


def test_dado_faltante_seguido_de_aprovacao_sensivel_com_reinicio(tmp_path: Path) -> None:
    """Testa transição completa: dado_faltante -> reinício -> aprovação sensível -> reinício -> concluído."""

    async def _run() -> None:
        db_path = tmp_path / "esteira.db"

        # Turno 1: falta o time
        llm1 = FakeGeminiLlm(
            model="fake-gemini",
            respostas=[
                {
                    "tipo": "admissao",
                    "pessoa": "Lucas Nogueira",
                    "time": None,
                    "cargo": "engenheiro-de-software",
                    "nivel": "senior",
                }
            ],
        )
        repo1 = Repositorio(caminho_banco=db_path)
        cli1 = FakeClienteSistemas(repositorio=repo1, atraso=0.03)
        orq1 = OrquestradorEsteira(
            repositorio=repo1,
            agente=AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=llm1),  # type: ignore[arg-type]
            cliente_sistemas=cli1,  # type: ignore[arg-type]
        )
        p1 = await orq1.iniciar_pedido("Admissão do Lucas Nogueira como engenheiro de software sênior.")
        assert p1.situacao == "aguardando_resposta"
        assert p1.pendencia is not None
        assert p1.pendencia.tipo == "dado_faltante"
        assert cli1.chamadas_criacao == []

        # Reinício 1 + Turno 2: informa time Plataforma (que possui itens sensíveis)
        llm2 = FakeGeminiLlm(
            model="fake-gemini",
            respostas=[
                {
                    "tipo": "admissao",
                    "pessoa": "Lucas Nogueira",
                    "time": "Plataforma",
                    "cargo": "engenheiro-de-software",
                    "nivel": "senior",
                }
            ],
        )
        repo2 = Repositorio(caminho_banco=db_path)
        cli2 = FakeClienteSistemas(repositorio=repo2, atraso=0.03)
        orq2 = OrquestradorEsteira(
            repositorio=repo2,
            agente=AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=llm2),  # type: ignore[arg-type]
            cliente_sistemas=cli2,  # type: ignore[arg-type]
        )
        p2 = await orq2.responder_pendencia(
            p1.pedido_id, p1.pendencia.id, {"texto": "É do time de Plataforma"}
        )
        assert p2.situacao == "aguardando_resposta"
        assert p2.pendencia is not None
        assert p2.pendencia.tipo == "aprovacao"
        assert p2.pendencia.gestor == "Sofia Arantes"
        assert "github:plataforma" in p2.acessos.criados
        assert "github:infraestrutura" not in p2.acessos.criados

        # Reinício 2 + Turno 3: gestora aprova
        llm3 = FakeGeminiLlm(model="fake-gemini", respostas=[])
        repo3 = Repositorio(caminho_banco=db_path)
        cli3 = FakeClienteSistemas(repositorio=repo3, atraso=0.03)
        orq3 = OrquestradorEsteira(
            repositorio=repo3,
            agente=AgenteTriagem(mcp_client=FakeMCPDiretorio(), model=llm3),  # type: ignore[arg-type]
            cliente_sistemas=cli3,  # type: ignore[arg-type]
        )
        p3 = await orq3.responder_pendencia(
            p1.pedido_id, p2.pendencia.id, {"aprovado": True}
        )
        assert p3.situacao == "concluido"
        assert p3.pendencia is None
        assert "github:infraestrutura" in p3.acessos.criados
        assert "nuvem:deploy-producao" in p3.acessos.criados
        assert sorted(cli3.chamadas_criacao) == [
            ("github", "github:infraestrutura"),
            ("nuvem", "nuvem:deploy-producao"),
        ]
        assert llm3.chamadas == []

    asyncio.run(_run())
