"""Motor determinístico de cálculo de políticas de acesso da Nimbus.

Lê dados/politica.json e computa deterministicamente a união dos blocos:
todos + por_time + por_nivel, separando itens sensíveis.
Não importa nada de nimbus/.
"""

import json
from pathlib import Path
from typing import Any

CAMINHO_POLITICA_PADRAO = Path("dados/politica.json")


def carregar_politica(caminho: Path = CAMINHO_POLITICA_PADRAO) -> dict[str, Any]:
    with caminho.open(encoding="utf-8") as f:
        return json.load(f)


def calcular_acessos_completos(
    politica: dict[str, Any],
    time: str,
    nivel: str,
) -> dict[str, Any]:
    """Calcula a união determinística de todos os acessos para o time e nível informados."""
    todos = politica.get("todos", {})
    por_time = politica.get("por_time", {}).get(time, {})
    por_nivel = politica.get("por_nivel", {}).get(nivel, {})

    tem_email = bool(todos.get("email", False))

    times_github = list(
        dict.fromkeys(
            todos.get("times_github", [])
            + por_time.get("times_github", [])
            + por_nivel.get("times_github", [])
        )
    )

    canais_chat = list(
        dict.fromkeys(
            todos.get("canais", [])
            + por_time.get("canais", [])
            + por_nivel.get("canais", [])
        )
    )

    papeis_nuvem = list(
        dict.fromkeys(
            todos.get("papeis_nuvem", [])
            + por_time.get("papeis_nuvem", [])
            + por_nivel.get("papeis_nuvem", [])
        )
    )

    return {
        "email": tem_email,
        "times_github": times_github,
        "canais": canais_chat,
        "papeis_nuvem": papeis_nuvem,
    }


def segregar_acessos(
    politica: dict[str, Any],
    acessos: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Separa os acessos calculados em (acessos_padrao, acessos_sensiveis)."""
    sensiveis_cfg = politica.get("sensiveis", {})
    sensiveis_github = set(sensiveis_cfg.get("times_github", []))
    sensiveis_nuvem = set(sensiveis_cfg.get("papeis_nuvem", []))
    sensiveis_canais = set(sensiveis_cfg.get("canais", []))

    times_sensiveis = [t for t in acessos["times_github"] if t in sensiveis_github]
    times_padrao = [t for t in acessos["times_github"] if t not in sensiveis_github]

    papeis_sensiveis = [p for p in acessos["papeis_nuvem"] if p in sensiveis_nuvem]
    papeis_padrao = [p for p in acessos["papeis_nuvem"] if p not in sensiveis_nuvem]

    canais_sensiveis = [c for c in acessos["canais"] if c in sensiveis_canais]
    canais_padrao = [c for c in acessos["canais"] if c not in sensiveis_canais]

    acessos_padrao = {
        "email": acessos["email"],
        "times_github": times_padrao,
        "canais": canais_padrao,
        "papeis_nuvem": papeis_padrao,
    }

    acessos_sensiveis = {
        "email": False,
        "times_github": times_sensiveis,
        "canais": canais_sensiveis,
        "papeis_nuvem": papeis_sensiveis,
    }

    return acessos_padrao, acessos_sensiveis


def serializar_acessos_em_lista(acessos: dict[str, Any]) -> list[str]:
    """Converte um dicionário de acessos em lista de strings identificando o sistema e o recurso."""
    itens: list[str] = []
    if acessos.get("email"):
        itens.append("email:conta")
    for time in acessos.get("times_github", []):
        itens.append(f"github:{time}")
    for canal in acessos.get("canais", []):
        itens.append(f"chat:{canal}")
    for papel in acessos.get("papeis_nuvem", []):
        itens.append(f"nuvem:{papel}")
    return itens
