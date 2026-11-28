"""Modelos Pydantic para a Esteira de Acessos da Nimbus."""

from typing import Any, Literal
from pydantic import BaseModel, Field


class CriarPedidoRequisicao(BaseModel):
    texto: str = Field(min_length=1, description="Texto em linguagem natural com o pedido do RH")


class RespostaDadoFaltante(BaseModel):
    texto: str = Field(min_length=1, description="Texto da resposta do RH")


class RespostaAprovacao(BaseModel):
    aprovado: bool = Field(description="Decisão do gestor sobre os acessos sensíveis")


class ResponderPendenciaRequisicao(BaseModel):
    pendencia_id: str = Field(min_length=1, description="ID da pendência sendo respondida")
    resposta: dict[str, Any] = Field(description="Objeto com a resposta (texto ou aprovado)")


class DadosPedidoEstruturado(BaseModel):
    tipo: Literal["admissao", "desligamento"]
    pessoa: str
    email: str | None = None
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None


class Pendencia(BaseModel):
    id: str
    tipo: Literal["dado_faltante", "aprovacao"]
    mensagem: str
    gestor: str | None = None
    acessos_sensiveis: list[str] | None = None


class ResumoAcessos(BaseModel):
    criados: list[str] = Field(default_factory=list)
    revogados: list[str] = Field(default_factory=list)


class PedidoResposta(BaseModel):
    pedido_id: str
    situacao: Literal["aguardando_resposta", "concluido", "falhou"]
    pendencia: Pendencia | None = None
    pedido: DadosPedidoEstruturado | None = None
    acessos: ResumoAcessos = Field(default_factory=ResumoAcessos)


class EventoTrilha(BaseModel):
    horario: str
    etapa: str
    detalhe: Any
