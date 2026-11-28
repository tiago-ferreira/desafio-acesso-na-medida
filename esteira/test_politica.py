"""Testes unitários para o cálculo de políticas de acesso."""

from esteira.politica import (
    carregar_politica,
    calcular_acessos_completos,
    segregar_acessos,
    serializar_acessos_em_lista,
)


def test_admissao_plataforma_senior():
    politica = carregar_politica()
    acessos = calcular_acessos_completos(politica, "plataforma", "senior")
    padrao, sensiveis = segregar_acessos(politica, acessos)

    padrao_str = serializar_acessos_em_lista(padrao)
    sensiveis_str = serializar_acessos_em_lista(sensiveis)

    assert "email:conta" in padrao_str
    assert "github:plataforma" in padrao_str
    assert "chat:geral" in padrao_str
    assert "chat:avisos" in padrao_str
    assert "chat:plataforma" in padrao_str
    assert "nuvem:leitura-basica" in padrao_str
    assert "nuvem:infra-leitura" in padrao_str
    assert "nuvem:deploy-homolog" in padrao_str

    # Sensíveis
    assert "github:infraestrutura" in sensiveis_str
    assert "nuvem:deploy-producao" in sensiveis_str
    assert "github:infraestrutura" not in padrao_str
    assert "nuvem:deploy-producao" not in padrao_str


def test_admissao_risco_pleno():
    politica = carregar_politica()
    acessos = calcular_acessos_completos(politica, "risco", "pleno")
    padrao, sensiveis = segregar_acessos(politica, acessos)

    padrao_str = serializar_acessos_em_lista(padrao)
    sensiveis_str = serializar_acessos_em_lista(sensiveis)

    assert "email:conta" in padrao_str
    assert "github:risco" in padrao_str
    assert "chat:risco" in padrao_str
    assert "nuvem:risco-leitura" in padrao_str
    assert "nuvem:deploy-homolog" in padrao_str
    assert len(sensiveis_str) == 0


def test_admissao_pagamentos_junior():
    politica = carregar_politica()
    acessos = calcular_acessos_completos(politica, "pagamentos", "junior")
    padrao, sensiveis = segregar_acessos(politica, acessos)

    padrao_str = serializar_acessos_em_lista(padrao)
    sensiveis_str = serializar_acessos_em_lista(sensiveis)

    assert "email:conta" in padrao_str
    assert "github:pagamentos" in padrao_str
    assert "chat:pagamentos" in padrao_str
    assert "nuvem:pagamentos-leitura" in padrao_str
    assert "nuvem:deploy-homolog" not in padrao_str
    assert len(sensiveis_str) == 0
