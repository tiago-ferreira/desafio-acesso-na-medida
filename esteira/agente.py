"""Agente de Triagem (Google ADK LlmAgent + Runner) e Cliente MCP para o Diretório da Nimbus."""

import asyncio
import json
import logging
import os
import re
import unicodedata
import uuid
from typing import Any, Literal

from dotenv import load_dotenv
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, Field

from esteira.modelos import DadosPedidoEstruturado

load_dotenv()

logger = logging.getLogger(__name__)

URL_MCP_PADRAO = os.environ.get("NIMBUS_MCP_URL", "http://localhost:8765/mcp")
MODELO_GEMINI_PADRAO = "gemini-3.1-flash-lite"
APP_NAME_TRIAGEM = "esteira_triagem"

INSTRUCAO_TRIAGEM = """Você é o agente de triagem de RH da empresa Nimbus.
Sua tarefa é extrair os dados estruturados de pedidos de admissão e desligamento escritos em português.

Regras obrigatórias:
1. Defina `tipo` como "admissao" ou "desligamento".
2. Extraia `pessoa` com o nome completo da pessoa exatamente como informado no texto.
3. Em pedidos de admissão, extraia `time`, `cargo` e `nivel` somente se estiverem explicitamente mencionados no texto.
4. NUNCA invente, deduza ou chute um time, cargo ou nível ausente. Se não estiver informado, retorne `null`.
5. Se o texto citar um time, cargo ou nível fora do padrão (por exemplo, um time inexistente como "Jurídico"), preserve o valor literalmente como informado para que a validação no diretório rejeite o dado.
6. Para termos conhecidos em português, normalize flexões de gênero e acentos quando apropriado:
   - "engenheira de software" / "engenheiro de software" -> "engenheiro-de-software"
   - "engenheira de dados" / "engenheiro de dados" -> "engenheiro-de-dados"
   - "analista de produto" -> "analista-de-produto"
   - "júnior" / "junior" -> "junior"
   - "pleno" / "plena" -> "pleno"
   - "sênior" / "senior" -> "senior"
7. Quando receber um contexto com extração parcial e uma resposta do RH a uma pergunta, preserve todos os campos já conhecidos e atualize apenas o(s) campo(s) informado(s) na resposta do RH, sem inventar valores.
8. Responda exclusivamente no formato JSON estruturado definido pelo schema ExtracaoPedido.
"""


def normalizar_texto(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _normalizar_genero_termo(texto: str) -> str:
    norm = normalizar_texto(texto).replace("-", " ")
    substituicoes = {
        "engenheira": "engenheiro",
        "plena": "pleno",
        "estagiaria": "estagiario",
    }
    palavras = [substituicoes.get(p, p) for p in norm.split()]
    return " ".join(palavras)


def gerar_email(nome_completo: str) -> str:
    """Gera primeiro.ultimo@nimbus.dev em minúsculas e sem acentos."""
    partes = nome_completo.strip().split()
    if not partes:
        return ""
    primeiro = normalizar_texto(partes[0])
    ultimo = normalizar_texto(partes[-1])
    return f"{primeiro}.{ultimo}@nimbus.dev"


class ClienteMCPDiretorio:
    """Cliente para o servidor FastMCP do diretório da Nimbus."""

    def __init__(self, url: str | None = None):
        self.url = url or os.environ.get("NIMBUS_MCP_URL", URL_MCP_PADRAO)

    async def _chamar_ferramenta(self, nome: str, argumentos: dict[str, Any]) -> dict[str, Any]:
        ultimo_erro: Exception | None = None
        for tentativa in range(3):
            try:
                async with streamable_http_client(self.url) as (read, write, *_):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        resultado = await session.call_tool(nome, argumentos)
                        if resultado.content and hasattr(resultado.content[0], "text"):
                            return json.loads(resultado.content[0].text)
                        return {}
            except Exception as exc:
                ultimo_erro = exc
                if tentativa < 2:
                    await asyncio.sleep(0.3 * (tentativa + 1))
                    continue
                raise ultimo_erro
        return {}

    async def listar_times(self) -> list[dict[str, Any]]:
        dados = await self._chamar_ferramenta("listar_times", {})
        return dados.get("times", [])

    async def consultar_time(self, nome_ou_id: str) -> dict[str, Any]:
        return await self._chamar_ferramenta("consultar_time", {"nome_ou_id": nome_ou_id})

    async def listar_cargos(self) -> dict[str, Any]:
        return await self._chamar_ferramenta("listar_cargos", {})

    async def consultar_colaborador(self, nome_ou_email: str) -> dict[str, Any]:
        return await self._chamar_ferramenta("consultar_colaborador", {"nome_ou_email": nome_ou_email})


class ExtracaoPedido(BaseModel):
    tipo: Literal["admissao", "desligamento"] = Field(description="admissao ou desligamento")
    pessoa: str = Field(description="Nome completo da pessoa")
    time: str | None = Field(default=None, description="Nome ou id do time")
    cargo: str | None = Field(default=None, description="Nome ou id do cargo")
    nivel: str | None = Field(default=None, description="junior, pleno ou senior")


def criar_agente_triagem(model: str | BaseLlm | None = None) -> LlmAgent:
    """Cria o LlmAgent do Google ADK responsável pela triagem estruturada dos pedidos do RH."""
    modelo = model or os.environ.get("GEMINI_MODEL", MODELO_GEMINI_PADRAO)
    return LlmAgent(
        name="agente_triagem",
        model=modelo,
        description="Interpreta pedidos de admissão e desligamento do RH da Nimbus em texto livre.",
        instruction=INSTRUCAO_TRIAGEM,
        output_schema=ExtracaoPedido,
        output_key="extracao",
        generate_content_config=types.GenerateContentConfig(temperature=0.0),
    )


class AgenteTriagem:
    """Wrapper de triagem baseado em Google ADK (LlmAgent + Runner) com validação via MCP."""

    def __init__(
        self,
        mcp_client: ClienteMCPDiretorio | None = None,
        model: str | BaseLlm | None = None,
    ):
        load_dotenv()
        self.mcp = mcp_client or ClienteMCPDiretorio()
        self.api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY", "")
        self._custom_model = isinstance(model, BaseLlm)
        self.model_name = (
            model.model
            if isinstance(model, BaseLlm)
            else (model or os.environ.get("GEMINI_MODEL", MODELO_GEMINI_PADRAO))
        )
        self.agent = criar_agente_triagem(model=model or self.model_name)
        self.session_service = InMemorySessionService()
        self.runner = Runner(
            agent=self.agent,
            app_name=APP_NAME_TRIAGEM,
            session_service=self.session_service,
            auto_create_session=True,
        )

    def _pode_chamar_llm(self) -> bool:
        if self._custom_model:
            return True
        return bool(self.api_key and self.api_key not in ("sua_chave_aqui", "mock_key"))

    async def _executar_llm_agent(self, mensagem: str) -> ExtracaoPedido | None:
        """Executa o LlmAgent de triagem através do Runner do Google ADK."""
        session_id = f"triagem_{uuid.uuid4().hex[:12]}"
        user_id = "rh"
        content = types.Content(role="user", parts=[types.Part(text=mensagem)])

        ultimo_texto: str | None = None
        ultimo_output: Any = None

        async for event in self.runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=content,
        ):
            if event.output is not None:
                ultimo_output = event.output
            if event.content and event.content.parts:
                partes_texto = [p.text for p in event.content.parts if p.text and not p.thought]
                if partes_texto:
                    ultimo_texto = "".join(partes_texto).strip()

        session = await self.session_service.get_session(
            app_name=APP_NAME_TRIAGEM,
            user_id=user_id,
            session_id=session_id,
        )
        if session and "extracao" in session.state and session.state["extracao"] is not None:
            bruto = session.state["extracao"]
            if isinstance(bruto, str):
                bruto = json.loads(bruto)
            return ExtracaoPedido.model_validate(bruto)

        if ultimo_output is not None:
            if isinstance(ultimo_output, str):
                ultimo_output = json.loads(ultimo_output)
            return ExtracaoPedido.model_validate(ultimo_output)

        if ultimo_texto:
            return ExtracaoPedido.model_validate_json(ultimo_texto)

        return None

    async def interpretar_texto(self, texto: str) -> ExtracaoPedido:
        """Interpreta o pedido em texto livre via LlmAgent executado por Runner (com fallback heurístico)."""
        if self._pode_chamar_llm():
            try:
                extracao = await self._executar_llm_agent(texto)
                if extracao is not None:
                    return extracao
            except Exception as exc:
                logger.warning("Falha ao executar LlmAgent de triagem via Runner (%s); usando parser heurístico.", exc)

        return self._parser_heuristico(texto)

    async def incorporar_resposta(
        self,
        extracao_atual: ExtracaoPedido,
        campo_faltante: str | None,
        pergunta: str,
        resposta_texto: str,
    ) -> ExtracaoPedido:
        """Incorpora a resposta do RH a uma pendência de dado faltante usando o LlmAgent via Runner."""
        if self._pode_chamar_llm():
            try:
                prompt = (
                    "Atualize a extração parcial do pedido de RH abaixo usando a resposta recebida.\n"
                    f"Extração atual (JSON): {extracao_atual.model_dump_json()}\n"
                    f"Campo solicitado: {campo_faltante or 'desconhecido'}\n"
                    f"Pergunta feita ao RH: {pergunta}\n"
                    f"Resposta do RH: {resposta_texto}\n\n"
                    "Preserve todos os campos já válidos da extração atual e atualize o campo solicitado "
                    "com exatamente o valor informado na resposta do RH (sem inventar nem substituir por outro)."
                )
                extracao = await self._executar_llm_agent(prompt)
                if extracao is not None:
                    return extracao
            except Exception as exc:
                logger.warning(
                    "Falha ao incorporar resposta via LlmAgent (%s); usando parser heurístico.", exc
                )

        return self._incorporar_resposta_heuristica(extracao_atual, campo_faltante, resposta_texto)

    def _incorporar_resposta_heuristica(
        self,
        extracao_atual: ExtracaoPedido,
        campo_faltante: str | None,
        resposta_texto: str,
    ) -> ExtracaoPedido:
        dados = extracao_atual.model_dump()
        texto_limpo = resposta_texto.strip(" .")
        t_norm = normalizar_texto(resposta_texto)

        if campo_faltante == "time" or (campo_faltante is None and not dados.get("time")):
            match_time = re.search(
                r"time\s+(?:de\s+|do\s+|da\s+)?(.+)",
                texto_limpo,
                re.IGNORECASE,
            )
            dados["time"] = match_time.group(1).strip(" .") if match_time else texto_limpo
        elif campo_faltante == "cargo":
            parcial = self._parser_heuristico(resposta_texto)
            dados["cargo"] = parcial.cargo or texto_limpo
        elif campo_faltante == "nivel":
            parcial = self._parser_heuristico(resposta_texto)
            dados["nivel"] = parcial.nivel or texto_limpo
        elif campo_faltante == "pessoa":
            dados["pessoa"] = texto_limpo
        else:
            parcial = self._parser_heuristico(resposta_texto)
            if not dados.get("time") and parcial.time:
                dados["time"] = parcial.time
            if not dados.get("cargo") and parcial.cargo:
                dados["cargo"] = parcial.cargo
            if not dados.get("nivel") and parcial.nivel:
                dados["nivel"] = parcial.nivel

        return ExtracaoPedido.model_validate(dados)

    def _parser_heuristico(self, texto: str) -> ExtracaoPedido:
        """Parser heurístico resiliente para fallback em ambiente sem chave Gemini."""
        t_norm = normalizar_texto(texto)
        tipo: Literal["admissao", "desligamento"] = (
            "desligamento" if "desligamento" in t_norm else "admissao"
        )

        # Extrair nome da pessoa
        pessoa = ""
        trecho_nome = texto
        for marcador in [" como ", " no time ", " para ", " último ", " ultimo ", ",", "."]:
            idx = trecho_nome.lower().find(marcador)
            if idx != -1:
                trecho_nome = trecho_nome[:idx]

        match = re.search(
            r"(?:admiss[aã]o|desligamento)\s+(?:da|do|de)\s+([a-zA-Zà-úÀ-Ú\s]+)",
            trecho_nome,
            re.IGNORECASE,
        )
        if match:
            pessoa = match.group(1).strip()
        else:
            match = re.search(r"(?:da|do|de)\s+([a-zA-Zà-úÀ-Ú]+(?:\s+[a-zA-Zà-úÀ-Ú]+)+)", trecho_nome)
            if match:
                pessoa = match.group(1).strip()
            else:
                pessoa = "Pessoa Não Identificada"

        # Nível
        nivel = None
        if "senior" in t_norm:
            nivel = "senior"
        elif "pleno" in t_norm or "plena" in t_norm:
            nivel = "pleno"
        elif "junior" in t_norm or "estagiario" in t_norm:
            nivel = "junior"

        # Cargo
        cargo = None
        if "engenheiro de software" in t_norm or "engenheira de software" in t_norm:
            cargo = "engenheiro-de-software"
        elif "engenheiro de dados" in t_norm or "engenheira de dados" in t_norm:
            cargo = "engenheiro-de-dados"
        elif "analista de produto" in t_norm:
            cargo = "analista-de-produto"

        # Time
        time = None
        match_time = re.search(r"time\s+(?:de\s+|do\s+|da\s+)?([a-zA-Zà-úÀ-Ú]+)", texto, re.IGNORECASE)
        if match_time:
            time = match_time.group(1).strip()
        elif "pagamentos" in t_norm:
            time = "pagamentos"
        elif "risco" in t_norm:
            time = "risco"
        elif "plataforma" in t_norm:
            time = "plataforma"
        elif "dados" in t_norm and cargo != "engenheiro-de-dados":
            time = "dados"

        return ExtracaoPedido(
            tipo=tipo,
            pessoa=pessoa,
            time=time,
            cargo=cargo,
            nivel=nivel,
        )

    async def validar_e_estruturar(
        self,
        extracao: ExtracaoPedido,
    ) -> tuple[DadosPedidoEstruturado | None, str | None, dict[str, Any] | None]:
        """Valida a extração consultando o diretório via servidor MCP.

        Retorna:
          (pedido_estruturado, erro_ou_pergunta, metadata)
        """
        if extracao.tipo == "desligamento":
            res = await self.mcp.consultar_colaborador(extracao.pessoa)
            if not res.get("encontrado"):
                return (
                    None,
                    f"Colaborador(a) '{extracao.pessoa}' não foi encontrado(a) no diretório.",
                    {"campo": "pessoa"},
                )
            return (
                DadosPedidoEstruturado(
                    tipo="desligamento",
                    pessoa=res["nome"],
                    email=res["email"],
                    time=res.get("time"),
                    cargo=res.get("cargo"),
                    nivel=res.get("nivel"),
                ),
                None,
                {},
            )

        # Admissão: verificar time
        if not extracao.time:
            return None, f"Qual é o time de {extracao.pessoa}?", {"campo": "time"}

        time_res = await self.mcp.consultar_time(extracao.time)
        if not time_res.get("encontrado"):
            return (
                None,
                f"O time '{extracao.time}' não existe no diretório. Qual é o time correto?",
                {"campo": "time"},
            )

        time_id = time_res["id"]
        gestor = time_res.get("gestor", {})

        # Admissão: verificar cargo e nível via MCP
        cargos_niveis = await self.mcp.listar_cargos()
        cargos_validos = {c["id"]: c["nome"] for c in cargos_niveis.get("cargos", [])}
        niveis_validos = cargos_niveis.get("niveis", [])

        # Mapeamento do cargo
        if not extracao.cargo:
            return None, f"Qual é o cargo de {extracao.pessoa}?", {"campo": "cargo"}

        cargo_id = None
        c_norm = _normalizar_genero_termo(extracao.cargo)
        for cid, cnome in cargos_validos.items():
            if c_norm in (_normalizar_genero_termo(cid), _normalizar_genero_termo(cnome)):
                cargo_id = cid
                break

        if not cargo_id:
            return (
                None,
                f"O cargo '{extracao.cargo}' não existe no diretório. Qual é o cargo correto?",
                {"campo": "cargo"},
            )

        # Mapeamento do nível
        if not extracao.nivel:
            return None, f"Qual é o nível de {extracao.pessoa}?", {"campo": "nivel"}

        nivel_id = None
        n_norm = _normalizar_genero_termo(extracao.nivel)
        for nid in niveis_validos:
            if n_norm == _normalizar_genero_termo(nid):
                nivel_id = nid
                break

        if not nivel_id:
            return (
                None,
                f"O nível '{extracao.nivel}' não existe no diretório. Qual é o nível correto?",
                {"campo": "nivel"},
            )

        email = gerar_email(extracao.pessoa)

        pedido_estruturado = DadosPedidoEstruturado(
            tipo="admissao",
            pessoa=extracao.pessoa,
            email=email,
            time=time_id,
            cargo=cargo_id,
            nivel=nivel_id,
        )

        metadata = {
            "gestor": gestor.get("nome"),
            "gestor_email": gestor.get("email"),
            "time_nome": time_res.get("nome"),
        }

        return pedido_estruturado, None, metadata
