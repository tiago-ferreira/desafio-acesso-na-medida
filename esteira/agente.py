"""Agente de Triagem e Cliente MCP para o Diretório da Nimbus."""

import json
import os
import re
import unicodedata
from typing import Any, Literal
from pydantic import BaseModel, Field

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from esteira.modelos import DadosPedidoEstruturado

URL_MCP_PADRAO = os.environ.get("NIMBUS_MCP_URL", "http://localhost:8765/mcp")


def normalizar_texto(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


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

    def __init__(self, url: str = URL_MCP_PADRAO):
        self.url = url

    async def _chamar_ferramenta(self, nome: str, argumentos: dict[str, Any]) -> dict[str, Any]:
        async with streamable_http_client(self.url) as (read, write, *_):
            async with ClientSession(read, write) as session:
                await session.initialize()
                resultado = await session.call_tool(nome, argumentos)
                if resultado.content and hasattr(resultado.content[0], "text"):
                    return json.loads(resultado.content[0].text)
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


class AgenteTriagem:
    def __init__(self, mcp_client: ClienteMCPDiretorio | None = None):
        self.mcp = mcp_client or ClienteMCPDiretorio()
        self.api_key = os.environ.get("GEMINI_API_KEY", "")
        self.model_name = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

    async def interpretar_texto(self, texto: str) -> ExtracaoPedido:
        """Interpreta o texto usando Gemini se a chave estiver configurada, ou parser determinístico."""
        if self.api_key and self.api_key not in ("sua_chave_aqui", "mock_key"):
            try:
                from google import genai
                from google.genai import types

                client = genai.Client(api_key=self.api_key)
                prompt = (
                    "Você é um especialista de RH da Nimbus. Extraia os dados estruturados do pedido abaixo.\n"
                    f"Texto: {texto}\n\n"
                    "Responda estritamente no formato JSON compatível com ExtracaoPedido."
                )
                response = client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=ExtracaoPedido,
                        temperature=0.0,
                    ),
                )
                if response.text:
                    dados = json.loads(response.text)
                    return ExtracaoPedido.model_validate(dados)
            except Exception as e:
                # Log e fallback seguro para garantir funcionamento sob instabilidade de cota/rede
                pass

        return self._parser_heuristico(texto)

    def _parser_heuristico(self, texto: str) -> ExtracaoPedido:
        """Parser heurístico resiliente para os padrões de texto do RH da Nimbus."""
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

        match = re.search(r"(?:admissao|desligamento)\s+(?:da|do|de)\s+([a-zA-Zà-úÀ-Ú\s]+)", trecho_nome, re.IGNORECASE)
        if match:
            pessoa = match.group(1).strip()
        else:
            match = re.search(r"(?:da|do|de)\s+([a-zA-Zà-úÀ-Ú]+(?:\s+[a-zA-Zà-úÀ-Ú]+)+)", trecho_nome)
            if match:
                pessoa = match.group(1).strip()
            else:
                pessoa = "Pessoa Não Identificada"

        if not pessoa:
            # Fallback para capturar palavras após preposição
            match = re.search(r"(?:da|do|de)\s+([a-zA-Zà-úÀ-Ú]+(?:\s+[a-zA-Zà-úÀ-Ú]+)+)", texto)
            if match:
                pessoa = match.group(1).strip()
            else:
                pessoa = "Pessoa Não Identificada"

        # Nível
        nivel = None
        if "senior" in t_norm or "senior" in t_norm:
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
        match_time = re.search(r"time\s+(?:de\s+)?([a-zA-Zà-úÀ-Ú]+)", texto, re.IGNORECASE)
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
        """
        Valida a extração consultando o diretório via MCP.
        Retorna:
          (pedido_estruturado, erro_ou_pergunta, metadata_pendencia)
        """
        if extracao.tipo == "desligamento":
            res = await self.mcp.consultar_colaborador(extracao.pessoa)
            if not res.get("encontrado"):
                return None, f"Colaborador(a) '{extracao.pessoa}' não foi encontrado(a) no diretório.", None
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
                None,
            )

        # Admissão: verificar time
        if not extracao.time:
            return None, f"Qual é o time de {extracao.pessoa}?", None

        time_res = await self.mcp.consultar_time(extracao.time)
        if not time_res.get("encontrado"):
            return None, f"O time '{extracao.time}' não existe no diretório. Qual é o time correto?", None

        time_id = time_res["id"]
        gestor = time_res.get("gestor", {})

        # Admissão: verificar cargo e nível
        cargos_niveis = await self.mcp.listar_cargos()
        cargos_validos = {c["id"]: c["nome"] for c in cargos_niveis.get("cargos", [])}
        niveis_validos = cargos_niveis.get("niveis", [])

        # Mapeamento do cargo
        cargo_id = None
        if extracao.cargo:
            c_norm = normalizar_texto(extracao.cargo)
            for cid, cnome in cargos_validos.items():
                if c_norm in (normalizar_texto(cid), normalizar_texto(cnome)):
                    cargo_id = cid
                    break

        if not cargo_id:
            return None, f"Qual é o cargo de {extracao.pessoa}?", None

        # Mapeamento do nível
        nivel_id = None
        if extracao.nivel:
            n_norm = normalizar_texto(extracao.nivel)
            for nid in niveis_validos:
                if n_norm == normalizar_texto(nid):
                    nivel_id = nid
                    break

        if not nivel_id:
            return None, f"Qual é o nível de {extracao.pessoa}?", None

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
