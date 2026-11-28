"""Repositório de persistência em SQLite para a Esteira de Acessos da Nimbus."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from esteira.modelos import (
    DadosPedidoEstruturado,
    EventoTrilha,
    PedidoResposta,
    Pendencia,
    ResumoAcessos,
)

CAMINHO_BANCO_PADRAO = Path("var/esteira.db")


def agora_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class Repositorio:
    def __init__(self, caminho_banco: Path = CAMINHO_BANCO_PADRAO):
        self.caminho_banco = caminho_banco
        self.caminho_banco.parent.mkdir(parents=True, exist_ok=True)
        self._inicializar_banco()

    def _conectar(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.caminho_banco)
        conn.row_factory = sqlite3.Row
        return conn

    def _inicializar_banco(self) -> None:
        with self._conectar() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pedidos (
                    id TEXT PRIMARY KEY,
                    situacao TEXT NOT NULL,
                    pedido_json TEXT,
                    acessos_json TEXT NOT NULL,
                    criado_em TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pendencias (
                    id TEXT PRIMARY KEY,
                    pedido_id TEXT NOT NULL,
                    tipo TEXT NOT NULL,
                    mensagem TEXT NOT NULL,
                    gestor TEXT,
                    acessos_sensiveis_json TEXT,
                    status TEXT NOT NULL,
                    criado_em TEXT NOT NULL,
                    FOREIGN KEY (pedido_id) REFERENCES pedidos(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trilha (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pedido_id TEXT NOT NULL,
                    horario TEXT NOT NULL,
                    etapa TEXT NOT NULL,
                    detalhe_json TEXT NOT NULL,
                    FOREIGN KEY (pedido_id) REFERENCES pedidos(id)
                )
                """
            )
            conn.commit()

    def salvar_pedido(
        self,
        pedido_id: str,
        situacao: str,
        pedido: DadosPedidoEstruturado | None = None,
        acessos: ResumoAcessos | None = None,
    ) -> None:
        agora = agora_iso()
        acessos_obj = acessos or ResumoAcessos()
        with self._conectar() as conn:
            conn.execute(
                """
                INSERT INTO pedidos (id, situacao, pedido_json, acessos_json, criado_em, atualizado_em)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    situacao = excluded.situacao,
                    pedido_json = COALESCE(excluded.pedido_json, pedidos.pedido_json),
                    acessos_json = excluded.acessos_json,
                    atualizado_em = excluded.atualizado_em
                """,
                (
                    pedido_id,
                    situacao,
                    pedido.model_dump_json() if pedido else None,
                    acessos_obj.model_dump_json(),
                    agora,
                    agora,
                ),
            )
            conn.commit()

    def atualizar_situacao(self, pedido_id: str, situacao: str) -> None:
        agora = agora_iso()
        with self._conectar() as conn:
            conn.execute(
                "UPDATE pedidos SET situacao = ?, atualizado_em = ? WHERE id = ?",
                (situacao, agora, pedido_id),
            )
            conn.commit()

    def atualizar_pedido_estruturado(self, pedido_id: str, pedido: DadosPedidoEstruturado) -> None:
        agora = agora_iso()
        with self._conectar() as conn:
            conn.execute(
                "UPDATE pedidos SET pedido_json = ?, atualizado_em = ? WHERE id = ?",
                (pedido.model_dump_json(), agora, pedido_id),
            )
            conn.commit()

    def registrar_acessos_criados(self, pedido_id: str, novos_criados: list[str]) -> None:
        pedido = self.obter_pedido(pedido_id)
        if not pedido:
            return
        criados = list(dict.fromkeys(pedido.acessos.criados + novos_criados))
        acessos = ResumoAcessos(criados=criados, revogados=pedido.acessos.revogados)
        with self._conectar() as conn:
            conn.execute(
                "UPDATE pedidos SET acessos_json = ?, atualizado_em = ? WHERE id = ?",
                (acessos.model_dump_json(), agora_iso(), pedido_id),
            )
            conn.commit()

    def registrar_acessos_revogados(self, pedido_id: str, novos_revogados: list[str]) -> None:
        pedido = self.obter_pedido(pedido_id)
        if not pedido:
            return
        revogados = list(dict.fromkeys(pedido.acessos.revogados + novos_revogados))
        acessos = ResumoAcessos(criados=pedido.acessos.criados, revogados=revogados)
        with self._conectar() as conn:
            conn.execute(
                "UPDATE pedidos SET acessos_json = ?, atualizado_em = ? WHERE id = ?",
                (acessos.model_dump_json(), agora_iso(), pedido_id),
            )
            conn.commit()

    def criar_pendencia(
        self,
        pendencia_id: str,
        pedido_id: str,
        tipo: str,
        mensagem: str,
        gestor: str | None = None,
        acessos_sensiveis: list[str] | None = None,
    ) -> Pendencia:
        agora = agora_iso()
        sensiveis_json = json.dumps(acessos_sensiveis) if acessos_sensiveis else None
        with self._conectar() as conn:
            conn.execute(
                """
                INSERT INTO pendencias (id, pedido_id, tipo, mensagem, gestor, acessos_sensiveis_json, status, criado_em)
                VALUES (?, ?, ?, ?, ?, ?, 'pendente', ?)
                """,
                (pendencia_id, pedido_id, tipo, mensagem, gestor, sensiveis_json, agora),
            )
            conn.commit()

        return Pendencia(
            id=pendencia_id,
            tipo=tipo,  # type: ignore
            mensagem=mensagem,
            gestor=gestor,
            acessos_sensiveis=acessos_sensiveis,
        )

    def obter_pendencia_ativa(self, pedido_id: str) -> Pendencia | None:
        with self._conectar() as conn:
            cursor = conn.execute(
                """
                SELECT id, tipo, mensagem, gestor, acessos_sensiveis_json
                FROM pendencias
                WHERE pedido_id = ? AND status = 'pendente'
                ORDER BY criado_em DESC LIMIT 1
                """,
                (pedido_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            sensiveis = json.loads(row["acessos_sensiveis_json"]) if row["acessos_sensiveis_json"] else None
            return Pendencia(
                id=row["id"],
                tipo=row["tipo"],
                mensagem=row["mensagem"],
                gestor=row["gestor"],
                acessos_sensiveis=sensiveis,
            )

    def concluir_pendencia(self, pedido_id: str, pendencia_id: str) -> bool:
        """Marca pendência como respondida. Retorna True se existia pendência ativa com esse ID."""
        with self._conectar() as conn:
            cursor = conn.execute(
                """
                UPDATE pendencias SET status = 'respondida'
                WHERE id = ? AND pedido_id = ? AND status = 'pendente'
                """,
                (pendencia_id, pedido_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    def obter_pedido(self, pedido_id: str) -> PedidoResposta | None:
        with self._conectar() as conn:
            cursor = conn.execute(
                "SELECT id, situacao, pedido_json, acessos_json FROM pedidos WHERE id = ?",
                (pedido_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None

            pedido_dados = (
                DadosPedidoEstruturado.model_validate_json(row["pedido_json"])
                if row["pedido_json"]
                else None
            )
            acessos = ResumoAcessos.model_validate_json(row["acessos_json"])
            pendencia = self.obter_pendencia_ativa(pedido_id)

            return PedidoResposta(
                pedido_id=row["id"],
                situacao=row["situacao"],
                pendencia=pendencia,
                pedido=pedido_dados,
                acessos=acessos,
            )

    def adicionar_evento_trilha(self, pedido_id: str, etapa: str, detalhe: Any) -> None:
        horario = agora_iso()
        detalhe_json = json.dumps(detalhe, ensure_ascii=False)
        with self._conectar() as conn:
            conn.execute(
                """
                INSERT INTO trilha (pedido_id, horario, etapa, detalhe_json)
                VALUES (?, ?, ?, ?)
                """,
                (pedido_id, horario, etapa, detalhe_json),
            )
            conn.commit()

    def listar_trilha(self, pedido_id: str) -> list[EventoTrilha]:
        with self._conectar() as conn:
            cursor = conn.execute(
                "SELECT horario, etapa, detalhe_json FROM trilha WHERE pedido_id = ? ORDER BY id ASC",
                (pedido_id,),
            )
            rows = cursor.fetchall()
            return [
                EventoTrilha(
                    horario=row["horario"],
                    etapa=row["etapa"],
                    detalhe=json.loads(row["detalhe_json"]),
                )
                for row in rows
            ]
