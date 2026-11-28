import os
import tempfile

_MIDIA = tempfile.mkdtemp(prefix="sinal-midia-")
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["MIDIA_DIR"] = _MIDIA
os.environ["GEMINI_API_KEY"] = ""
os.environ["WAHA_BASE_URL"] = ""

import pytest
from fastapi.testclient import TestClient

from rest_api.db import Base, obter_engine
from rest_api.main import app, get_settings


@pytest.fixture
def cliente():
    app.dependency_overrides.clear()
    get_settings.cache_clear()
    app.state.onibus = None
    with TestClient(app) as http:
        engine = obter_engine()
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)

        def encaminhar_denuncia(_settings, _texto, _historico=None, _denuncia_aberta=None):
            return {
                "destino": "denuncia",
                "origem": "",
                "destino_lugar": "",
                "linha": "",
                "local": "",
            }

        app.state.agentes.rotear = encaminhar_denuncia
        yield http
    app.state.onibus = None
    app.dependency_overrides.clear()
    get_settings.cache_clear()
