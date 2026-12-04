"""Cliente HTTP assíncrono resiliente para os sistemas simulados da Nimbus.

Garante:
- Idempotência no Chat via Idempotency-Key;
- Anti-duplicação na Nuvem com verificação prévia (GET) antes de retentar após 504/timeout;
- Tratamento de 409 no E-mail e 200 no GitHub;
- Provisionamento paralelo com asyncio.gather (sobreposição temporal comprovável);
- Registro de cada chamada na trilha de auditoria.
"""

import asyncio
import os
from typing import Any
import httpx

from esteira.repositorio import Repositorio

URL_SISTEMAS_PADRAO = os.environ.get("NIMBUS_SISTEMAS_URL", "http://localhost:8100")


class ClienteSistemas:
    def __init__(
        self,
        base_url: str = URL_SISTEMAS_PADRAO,
        repositorio: Repositorio | None = None,
        max_tentativas: int = 6,
        espera_inicial: float = 0.5,
    ):
        self.base_url = base_url.rstrip("/")
        self.repositorio = repositorio
        self.max_tentativas = max_tentativas
        self.espera_inicial = espera_inicial

    def _registrar(
        self,
        pedido_id: str,
        sistema: str,
        operacao: str,
        metodo: str,
        url: str,
        status: int,
        detalhes: Any = None,
    ) -> None:
        if self.repositorio:
            self.repositorio.adicionar_evento_trilha(
                pedido_id,
                "chamada_sistema",
                {
                    "sistema": sistema,
                    "operacao": operacao,
                    "metodo": metodo,
                    "url": url,
                    "status": status,
                    "detalhes": detalhes,
                },
            )

    # -------------------------------------------------------------
    # E-MAIL
    # -------------------------------------------------------------

    async def criar_conta_email(self, pedido_id: str, email: str) -> str:
        url = f"{self.base_url}/email/contas"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    resp = await client.post(url, json={"email": email})
                    self._registrar(pedido_id, "email", "criar_conta", "POST", url, resp.status_code)
                    if resp.status_code in (201, 409):
                        return f"email:{email}"
                    if resp.status_code in (503, 504):
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
            raise RuntimeError(f"Falha ao criar conta de e-mail para {email}")

    async def remover_conta_email(self, pedido_id: str, email: str) -> None:
        url = f"{self.base_url}/email/contas/{email}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    resp = await client.delete(url)
                    self._registrar(pedido_id, "email", "remover_conta", "DELETE", url, resp.status_code)
                    if resp.status_code in (204, 404):
                        return
                    if resp.status_code in (503, 504):
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
            raise RuntimeError(f"Falha ao remover conta de e-mail para {email}")

    # -------------------------------------------------------------
    # GITHUB
    # -------------------------------------------------------------

    async def adicionar_membro_github(self, pedido_id: str, time: str, email: str) -> str:
        url = f"{self.base_url}/github/times/{time}/membros/{email}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    resp = await client.put(url)
                    self._registrar(pedido_id, "github", "adicionar_membro", "PUT", url, resp.status_code)
                    if resp.status_code == 200:
                        return f"github:{time}"
                    if resp.status_code in (503, 504):
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
            raise RuntimeError(f"Falha ao adicionar {email} no time {time} do GitHub")

    async def remover_membro_github(self, pedido_id: str, time: str, email: str) -> None:
        url = f"{self.base_url}/github/times/{time}/membros/{email}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    resp = await client.delete(url)
                    self._registrar(pedido_id, "github", "remover_membro", "DELETE", url, resp.status_code)
                    if resp.status_code == 204:
                        return
                    if resp.status_code in (503, 504):
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
            raise RuntimeError(f"Falha ao remover {email} do time {time} do GitHub")

    # -------------------------------------------------------------
    # CHAT
    # -------------------------------------------------------------

    async def adicionar_membro_chat(self, pedido_id: str, canal: str, email: str) -> str:
        url = f"{self.base_url}/chat/canais/{canal}/membros"
        chave_idempotencia = f"{pedido_id}:{canal}:{email}"
        headers = {"Idempotency-Key": chave_idempotencia}
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    resp = await client.post(url, json={"email": email}, headers=headers)
                    self._registrar(pedido_id, "chat", "adicionar_membro", "POST", url, resp.status_code)
                    if resp.status_code in (200, 201):
                        return f"chat:{canal}"
                    if resp.status_code in (503, 504):
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
            raise RuntimeError(f"Falha ao adicionar {email} no canal {canal} do Chat")

    async def remover_membro_chat(self, pedido_id: str, canal: str, email: str) -> None:
        url = f"{self.base_url}/chat/canais/{canal}/membros/{email}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    resp = await client.delete(url)
                    self._registrar(pedido_id, "chat", "remover_membro", "DELETE", url, resp.status_code)
                    if resp.status_code == 204:
                        return
                    if resp.status_code in (503, 504):
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))

    # -------------------------------------------------------------
    # NUVEM
    # -------------------------------------------------------------

    async def _verificar_papel_nuvem_existente(self, email: str, papel: str) -> bool:
        """Consulta leitura de papéis na nuvem (efeito nenhum) para verificar se já foi atribuído."""
        url = f"{self.base_url}/nuvem/papeis"
        async with httpx.AsyncClient(timeout=10.0) as client:
            try:
                resp = await client.get(url, params={"email": email})
                if resp.status_code == 200:
                    dados = resp.json()
                    for at in dados.get("atribuicoes", []):
                        if at.get("papel") == papel:
                            return True
            except Exception:
                pass
        return False

    async def atribuir_papel_nuvem(self, pedido_id: str, email: str, papel: str) -> str:
        url = f"{self.base_url}/nuvem/papeis"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    # Antes de qualquer tentativa após erro/504, checar se já existe
                    if tentativa > 0:
                        ja_tem = await self._verificar_papel_nuvem_existente(email, papel)
                        if ja_tem:
                            return f"nuvem:{papel}"

                    resp = await client.post(url, json={"email": email, "papel": papel})
                    self._registrar(pedido_id, "nuvem", "atribuir_papel", "POST", url, resp.status_code)
                    if resp.status_code == 201:
                        return f"nuvem:{papel}"
                    if resp.status_code in (503, 504):
                        # Se foi 504 (grava_e_falha), checar imediatamente se gravou
                        if resp.status_code == 504:
                            ja_gravou = await self._verificar_papel_nuvem_existente(email, papel)
                            if ja_gravou:
                                return f"nuvem:{papel}"
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    ja_gravou = await self._verificar_papel_nuvem_existente(email, papel)
                    if ja_gravou:
                        return f"nuvem:{papel}"
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
            raise RuntimeError(f"Falha ao atribuir papel {papel} na Nuvem para {email}")

    async def listar_atribuicoes_nuvem(self, email: str) -> list[dict[str, Any]]:
        url = f"{self.base_url}/nuvem/papeis"
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params={"email": email})
            if resp.status_code == 200:
                return resp.json().get("atribuicoes", [])
        return []

    async def remover_atribuicao_nuvem(self, pedido_id: str, id_atribuicao: str) -> None:
        url = f"{self.base_url}/nuvem/papeis/{id_atribuicao}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for tentativa in range(self.max_tentativas):
                try:
                    resp = await client.delete(url)
                    self._registrar(pedido_id, "nuvem", "remover_atribuicao", "DELETE", url, resp.status_code)
                    if resp.status_code in (204, 404):
                        return
                    if resp.status_code in (503, 504):
                        await asyncio.sleep(self.espera_inicial * (1.5**tentativa))
                        continue
                except (httpx.ConnectError, httpx.TimeoutException):
                    await asyncio.sleep(self.espera_inicial * (1.5**tentativa))

    # -------------------------------------------------------------
    # OPERAÇÕES POR SISTEMA (PARA OS NÓS PARALELOS DO WORKFLOW)
    # -------------------------------------------------------------

    async def provisionar_email(
        self, pedido_id: str, email: str, acessos: dict[str, Any]
    ) -> list[str]:
        if not acessos.get("email"):
            return []
        criado = await self.criar_conta_email(pedido_id, email)
        criados = [criado]
        if self.repositorio:
            self.repositorio.registrar_acessos_criados(pedido_id, criados)
        return criados

    async def provisionar_github(
        self, pedido_id: str, email: str, acessos: dict[str, Any]
    ) -> list[str]:
        times = acessos.get("times_github", [])
        if not times:
            return []
        criados = list(
            await asyncio.gather(*(self.adicionar_membro_github(pedido_id, t, email) for t in times))
        )
        if self.repositorio and criados:
            self.repositorio.registrar_acessos_criados(pedido_id, criados)
        return criados

    async def provisionar_chat(
        self, pedido_id: str, email: str, acessos: dict[str, Any]
    ) -> list[str]:
        canais = acessos.get("canais", [])
        if not canais:
            return []
        criados = list(
            await asyncio.gather(*(self.adicionar_membro_chat(pedido_id, c, email) for c in canais))
        )
        if self.repositorio and criados:
            self.repositorio.registrar_acessos_criados(pedido_id, criados)
        return criados

    async def provisionar_nuvem(
        self, pedido_id: str, email: str, acessos: dict[str, Any]
    ) -> list[str]:
        papeis = acessos.get("papeis_nuvem", [])
        if not papeis:
            return []
        criados = list(
            await asyncio.gather(*(self.atribuir_papel_nuvem(pedido_id, email, p) for p in papeis))
        )
        if self.repositorio and criados:
            self.repositorio.registrar_acessos_criados(pedido_id, criados)
        return criados

    async def revogar_email(self, pedido_id: str, email: str) -> list[str]:
        await self.remover_conta_email(pedido_id, email)
        revogados = [f"email:{email}"]
        if self.repositorio:
            self.repositorio.registrar_acessos_revogados(pedido_id, revogados)
        return revogados

    async def revogar_github(
        self, pedido_id: str, email: str, politica: dict[str, Any]
    ) -> list[str]:
        times_github: set[str] = set(politica.get("todos", {}).get("times_github", []))
        for bloco in politica.get("por_time", {}).values():
            times_github.update(bloco.get("times_github", []))
        for bloco in politica.get("por_nivel", {}).values():
            times_github.update(bloco.get("times_github", []))
        times_github.update(politica.get("sensiveis", {}).get("times_github", []))

        times_ordenados = sorted(times_github)
        if not times_ordenados:
            return []
        await asyncio.gather(*(self.remover_membro_github(pedido_id, t, email) for t in times_ordenados))
        revogados = [f"github:{t}" for t in times_ordenados]
        if self.repositorio:
            self.repositorio.registrar_acessos_revogados(pedido_id, revogados)
        return revogados

    async def revogar_chat(
        self, pedido_id: str, email: str, politica: dict[str, Any]
    ) -> list[str]:
        canais_chat: set[str] = set(politica.get("todos", {}).get("canais", []))
        for bloco in politica.get("por_time", {}).values():
            canais_chat.update(bloco.get("canais", []))
        for bloco in politica.get("por_nivel", {}).values():
            canais_chat.update(bloco.get("canais", []))
        canais_chat.update(politica.get("sensiveis", {}).get("canais", []))

        canais_ordenados = sorted(canais_chat)
        if not canais_ordenados:
            return []
        await asyncio.gather(*(self.remover_membro_chat(pedido_id, c, email) for c in canais_ordenados))
        revogados = [f"chat:{c}" for c in canais_ordenados]
        if self.repositorio:
            self.repositorio.registrar_acessos_revogados(pedido_id, revogados)
        return revogados

    async def revogar_nuvem(self, pedido_id: str, email: str) -> list[str]:
        atribuicoes = await self.listar_atribuicoes_nuvem(email)
        if not atribuicoes:
            return []
        await asyncio.gather(*(self.remover_atribuicao_nuvem(pedido_id, at["id"]) for at in atribuicoes))
        revogados = [f"nuvem:{at['papel']}" for at in atribuicoes]
        if self.repositorio:
            self.repositorio.registrar_acessos_revogados(pedido_id, revogados)
        return revogados

    # -------------------------------------------------------------
    # ORQUESTRAÇÃO PARALELA (GARANTIA 4)
    # -------------------------------------------------------------

    async def provisionar_acessos_paralelo(
        self,
        pedido_id: str,
        email: str,
        acessos: dict[str, Any],
    ) -> list[str]:
        """Dispara todas as chamadas de provisionamento aos sistemas concorrentemente via asyncio.gather."""
        resultados = await asyncio.gather(
            self.provisionar_email(pedido_id, email, acessos),
            self.provisionar_github(pedido_id, email, acessos),
            self.provisionar_chat(pedido_id, email, acessos),
            self.provisionar_nuvem(pedido_id, email, acessos),
        )
        return [item for lista in resultados for item in lista]

    async def revogar_todos_acessos_paralelo(
        self,
        pedido_id: str,
        email: str,
        politica: dict[str, Any],
    ) -> list[str]:
        """Revoga todos os acessos do colaborador nos 4 sistemas concorrentemente (Garantia 5)."""
        resultados = await asyncio.gather(
            self.revogar_email(pedido_id, email),
            self.revogar_github(pedido_id, email, politica),
            self.revogar_chat(pedido_id, email, politica),
            self.revogar_nuvem(pedido_id, email),
        )
        return [item for lista in resultados for item in lista]
