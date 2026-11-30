"""TDD — lote API S4: decimal curto `2.5` deve ser tratado como `2,5`.

A base SINAPI grava decimais com vírgula (`SECAO NOMINAL 2,5 MM2`). Sem
normalização, `fio de cobre 2.5` não casa o token `2,5`; o AND falha e o
pipeline relaxa para OR, devolvendo milhares de itens com `meta.relaxed=True`.
Estes testes são puros (sem DB, sem FastAPI) e rodam no host.
"""

from pathlib import Path

import pytest

from api.search_normalize import normalizar_decimal_tokens


# ── Helper puro: converte SOMENTE o decimal curto ────────────────────────────

@pytest.mark.parametrize(
    "entrada, esperado",
    [
        ("fio de cobre 2.5", "fio de cobre 2,5"),
        ("2.5", "2,5"),
        ("0.5", "0,5"),
        ("12.72", "12,72"),
        ("fio 2.5 e 3.5", "fio 2,5 e 3,5"),
        # idempotência: a query já normalizada não muda no fallback OR
        ("fio de cobre 2,5", "fio de cobre 2,5"),
    ],
)
def test_decimal_curto_e_convertido_para_virgula(entrada, esperado):
    assert normalizar_decimal_tokens(entrada) == esperado, (
        f"2.5 deve ser normalizado para 2,5 antes da tokenização; "
        f"entrada={entrada!r}, obtido={normalizar_decimal_tokens(entrada)!r}"
    )


@pytest.mark.parametrize(
    "entrada",
    [
        "NBR 12.721",              # norma: 3 dígitos depois do ponto
        "12.721",
        "v1.2.3",                  # versão
        "1.2.3",
        "192.0.2.1",               # IP (bloco de documentação RFC 5737)
        "198.51.100.7",
        "2.500",                   # 3 dígitos depois
        "123.45",                  # 3 dígitos antes
        "2.5.6",                   # ponto adjacente ao decimal
        "abc2.5",                  # preso a palavra não é decimal isolado
        "2,5 MM2",                 # já em pt-BR
        "",
    ],
)
def test_formatos_que_nao_sao_decimal_curto_ficam_intactos(entrada):
    assert normalizar_decimal_tokens(entrada) == entrada, (
        f"2.5 é o único alvo; {entrada!r} não deve ser alterado"
    )


def test_tokens_de_2_5_e_2_5_sao_identicos():
    """Contrato do AND: as duas grafias produzem exatamente o mesmo token."""
    com_ponto = normalizar_decimal_tokens("fio de cobre 2.5").split()
    com_virgula = normalizar_decimal_tokens("fio de cobre 2,5").split()
    assert com_ponto == com_virgula, (
        f"2.5 e 2,5 devem gerar os mesmos tokens; obtido {com_ponto!r} vs {com_virgula!r}"
    )


# ── Contrato de wiring (sem DB): helper aplicado antes da tokenização ───────

_CRUD = (Path(__file__).resolve().parents[1] / "api" / "crud.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("funcao", ["_search_where", "search_unified", "search_suggest"])
def test_busca_normaliza_antes_de_tokenizar(funcao):
    inicio = _CRUD.index(f"def {funcao}(")
    fim = _CRUD.find("\ndef ", inicio + 1)
    corpo = _CRUD[inicio: fim if fim != -1 else len(_CRUD)]
    padrao = "_normalize_search_q(normalizar_decimal_tokens(q))"
    termo = corpo.find(padrao)
    assert termo != -1, (
        f"2.5 precisa ser normalizado em {funcao} antes de formar o termo; "
        f"padrão {padrao!r} ausente"
    )
    # suggest não tokeniza; as buscas multi-termo devem tokenizar depois.
    if funcao in ("_search_where", "search_unified"):
        tokeniza = corpo.find("_tokenize_query(")
        assert tokeniza != -1 and termo < tokeniza, (
            f"2.5 deve ser normalizado ANTES da tokenização em {funcao}"
        )


def test_sinal_de_relaxamento_continua_presente():
    """A normalização não pode esconder degradação: o fallback OR segue sinalizado."""
    assert 'result["relaxed"] = True' in _CRUD, (
        "normalizar 2.5 não pode esconder degradação: o sinal 'relaxed' deve permanecer"
    )
