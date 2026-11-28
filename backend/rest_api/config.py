from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

RAIZ = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    database_url: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    waha_base_url: str = ""
    waha_api_key: str = ""
    waha_session: str = "default"
    midia_dir: str = ""
    sessao_minutos: int = 30

    model_config = SettingsConfigDict(
        env_file=str(RAIZ / ".env"),
        extra="ignore",
    )

    @model_validator(mode="after")
    def completar_caminhos(self):
        if not self.midia_dir:
            self.midia_dir = str(RAIZ / "data" / "midia")
        else:
            caminho = Path(self.midia_dir)
            if not caminho.is_absolute():
                caminho = RAIZ / caminho
            self.midia_dir = str(caminho)

        if not self.database_url:
            self.database_url = f"sqlite:///{RAIZ / 'data' / 'sinal.db'}"
        elif (
            self.database_url.startswith("sqlite:///")
            and ":memory:" not in self.database_url
        ):
            bruto = self.database_url.removeprefix("sqlite:///")
            caminho = Path(bruto)
            if not caminho.is_absolute():
                caminho = RAIZ / caminho
            self.database_url = f"sqlite:///{caminho}"
        return self
