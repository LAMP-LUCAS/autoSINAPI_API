"""Normalização de query de busca — helper puro, sem dependências de app/DB (S4).

A base SINAPI grava decimais com vírgula (`SECAO NOMINAL 2,5 MM2`), enquanto o
usuário costuma digitar `2.5`. Sem normalização, o token `2.5` não casa o
texto; o AND do `_build_token_match` falha e o pipeline relaxa para OR,
devolvendo milhares de itens. Aqui convertemos SOMENTE o decimal curto.

Fora do alvo (preservados): normas (`12.721`), versões (`v1.2.3`), IPs
(`192.0.2.1`, endereço de documentação), números com 3+ dígitos de qualquer
lado do ponto e qualquer
token colado a palavra (`abc2.5`). A operação é idempotente: `2,5` segue `2,5`.
"""

import re
from typing import Optional

# `\b` garante token isolado; os lookarounds impedem casar um pedaço de uma
# sequência maior (12.721, v1.2.3, 192.0.2.1, 2.5.6).
_DECIMAL_CURTO = re.compile(r"(?<![\d.])\b(\d{1,2})\.(\d{1,2})\b(?![\d.])")


def normalizar_decimal_tokens(q: Optional[str]) -> str:
    """Converte `2.5` → `2,5` em decimais curtos isolados; preserva o resto."""
    return _DECIMAL_CURTO.sub(r"\1,\2", q or "")
