"""Fixtures compartilhadas da suíte do repo AutoSINAPI API.

Permite importar `api.main` e colegas no host sem exigir o `.env` do container:
`api.config.Settings` e `api.database` exigem `DATABASE_URL`. Aqui usamos um
valor inerte (nunca conecta de fato) apenas para permitir a coleção/import.

Não há mais `pytest_plugins` apontando para `conftest_leads`: esse plugin era
a porta de entrada de leads, que migrou para `saas-gateway` junto com o
`api.public_leads`. Registrá-lo aqui depois que o módulo saiu deu num fixture
`autouse` que importava um arquivo inexistente em TODA a suíte — 543 erros e
zero testes executando. Fixtures do produto ficam neste arquivo ou em
`conftest_*.py` importado explicitamente pelo teste que as usa.
"""

import os
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://t:t@localhost:5432/t")

# O toolkit `autosinapi` (submódulo AutoSINAPI/) só é importável no container,
# onde está em /app/AutoSINAPI. No host ele não está no sys.path, e
# `api.main → api.tasks → import autosinapi` derrubava a COLEÇÃO de todo
# arquivo que importasse `api.main` — os 5 erros "pré-existentes".
#
# Antes disto cada arquivo de teste que precisava do toolkit fazia este insert
# no próprio topo. Como pytest importa os módulos em ordem alfabética, só
# funcionava para quem vinha DEPOIS de `test_etl_events`: `test_admin_token`,
# `test_auth_errors_docs`, `test_bi_enrichment`, `test_endpoint_summaries` e
# `test_etl_discover_local` falhavam sempre. Erro de ordem, não de layout.
_AUTOSINAPI_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "AutoSINAPI"
)
if _AUTOSINAPI_PATH not in sys.path:
    sys.path.insert(0, _AUTOSINAPI_PATH)
