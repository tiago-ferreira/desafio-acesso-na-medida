"""API FastAPI para a Esteira de Acessos da Nimbus."""

import os
from typing import Any
from dotenv import load_dotenv
import uvicorn
from fastapi import FastAPI, HTTPException, status
from fastapi.responses import JSONResponse

load_dotenv()

from esteira.modelos import (
    CriarPedidoRequisicao,
    EventoTrilha,
    PedidoResposta,
    ResponderPendenciaRequisicao,
)
from esteira.repositorio import Repositorio
from esteira.workflow import OrquestradorEsteira

HOST = "0.0.0.0"
PORTA = int(os.environ.get("PORTA", "8000"))

app = FastAPI(
    title="Esteira de Acessos da Nimbus",
    description="API HTTP oficial para automação de pedidos de admissão e desligamento com Google ADK",
    version="1.0.0",
)

repositorio = Repositorio()
orquestrador = OrquestradorEsteira(repositorio=repositorio)


@app.post(
    "/pedidos",
    status_code=status.HTTP_201_CREATED,
    response_model=PedidoResposta,
    summary="Abre um novo pedido de admissão ou desligamento",
)
async def criar_pedido(requisicao: CriarPedidoRequisicao) -> PedidoResposta:
    try:
        resultado = await orquestrador.iniciar_pedido(requisicao.texto)
        return resultado
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Erro ao processar pedido: {str(e)}",
        )


@app.post(
    "/pedidos/{pedido_id}/respostas",
    status_code=status.HTTP_200_OK,
    response_model=PedidoResposta,
    summary="Responde uma pendência de dado faltante ou aprovação",
)
async def responder_pendencia(
    pedido_id: str,
    requisicao: ResponderPendenciaRequisicao,
) -> PedidoResposta:
    pedido = repositorio.obter_pedido(pedido_id)
    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pedido {pedido_id} não encontrado",
        )

    try:
        resultado = await orquestrador.responder_pendencia(
            pedido_id=pedido_id,
            pendencia_id=requisicao.pendencia_id,
            resposta=requisicao.resposta,
        )
        return resultado
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pedido {pedido_id} não encontrado",
        )
    except ValueError as e:
        # Pendência inexistente ou já respondida -> 409 Conflict
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )


@app.get(
    "/pedidos/{pedido_id}",
    status_code=status.HTTP_200_OK,
    response_model=PedidoResposta,
    summary="Consulta a situação atual de um pedido",
)
async def consultar_pedido(pedido_id: str) -> PedidoResposta:
    pedido = repositorio.obter_pedido(pedido_id)
    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pedido {pedido_id} não encontrado",
        )
    return pedido


@app.get(
    "/pedidos/{pedido_id}/trilha",
    status_code=status.HTTP_200_OK,
    response_model=list[EventoTrilha],
    summary="Consulta a trilha de auditoria completa de um pedido",
)
async def consultar_trilha(pedido_id: str) -> list[EventoTrilha]:
    pedido = repositorio.obter_pedido(pedido_id)
    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pedido {pedido_id} não encontrado",
        )
    return repositorio.listar_trilha(pedido_id)


def main() -> None:
    print(f"API da Esteira de Acessos iniciando em http://localhost:{PORTA}")
    uvicorn.run("esteira.api:app", host=HOST, port=PORTA, reload=False)


if __name__ == "__main__":
    main()
