import json
import re
from functools import lru_cache
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _parse_list(value: object) -> object:
    """Aceita lista, JSON (`["a","b"]`) ou texto separado por vírgula (`a,b`)."""
    if isinstance(value, str):
        text = value.strip()
        value = json.loads(text) if text.startswith("[") else text.split(",")
    if isinstance(value, (list, tuple)):
        cleaned = [v.strip() if isinstance(v, str) else v for v in value]
        return list(dict.fromkeys(v for v in cleaned if v != ""))
    return value


def _clean_points(value: dict[str, int]) -> dict[str, int]:
    return {k.strip(): v for k, v in value.items() if k.strip()}


StrList = Annotated[list[str], NoDecode, BeforeValidator(_parse_list)]
Points = Annotated[int, Field(ge=-100, le=100)]
PointsMap = Annotated[dict[str, Points], AfterValidator(_clean_points)]

Seniority = Literal["intern", "trainee", "entry_level", "junior", "pleno", "senior", "staff"]
Modality = Literal["remoto", "hibrido", "presencial"]
ChoiceSeniorities = Annotated[list[Seniority], NoDecode, BeforeValidator(_parse_list)]
ChoiceModalities = Annotated[list[Modality], NoDecode, BeforeValidator(_parse_list)]


class SearchQueryItem(BaseModel):
    query: str = Field(min_length=2, max_length=2000)
    family: str = Field(default="geral", max_length=100)
    kind: Literal["simple", "boolean"] = "simple"
    enabled: bool = True


class SourceFields(BaseModel):
    """Onde achar cada dado numa API JSON (`a.b` para campos aninhados). Vazio = automático."""

    items: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=200)
    url: str = Field(default="", max_length=200)
    company: str = Field(default="", max_length=200)
    location: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=200)


class CustomSourceItem(BaseModel):
    id: str = Field(pattern=r"^custom-[a-z0-9-]{1,80}$")
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(max_length=2000)
    api_url: str = Field(max_length=2000)
    kind: Literal["greenhouse", "lever", "ashby", "rss", "json"]
    enabled: bool = True
    fields: SourceFields | None = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # VAR= (vazio) no .env equivale a não definir
        env_ignore_empty=True,
    )

    # App
    app_name: str = Field(default="job-finder")
    app_env: str = Field(default="development")
    debug: bool = Field(default=False)
    log_level: str = Field(default="INFO")
    api_port: int = Field(default=8000)

    # Acesso à API (só via .env: não editável pelo painel)
    api_token: str | None = Field(default=None, description="Se definido, exige Bearer token")
    cors_origins: StrList = Field(default=[])
    allowed_hosts: StrList = Field(default=["localhost", "127.0.0.1", "api"])

    # Database
    database_url: str = Field(
        default="postgresql+psycopg://postgres:postgres@localhost:5432/job_finder"
    )

    # Perfil / filtro de relevância (aplicado antes de persistir)
    filter_enabled: bool = Field(default=True)
    accepted_seniorities: ChoiceSeniorities = Field(default=["junior", "pleno"])
    accept_unknown_seniority: bool = Field(default=True)
    accepted_modalities: ChoiceModalities = Field(default=["remoto", "hibrido"])
    accept_unknown_modality: bool = Field(default=True)
    max_experience_years: int = Field(default=10, ge=1, le=50)
    non_tech_keywords: StrList = Field(
        default=["vendas", "marketing", "rh", "recrutamento", "vendedor"]
    )
    blocked_keywords: StrList = Field(default=[])

    # Buscas: None = usa config/search_queries.yaml
    search_queries: list[SearchQueryItem] | None = Field(default=None)

    # Fontes
    enabled_sources: StrList = Field(
        default=[
            "linkedin",
            "greenhouse",
            "jobicy",
            "getonbrd",
            "remoteok",
            "weworkremotely",
            "landingjobs",
        ]
    )
    # gerenciadas pela tela Fontes
    custom_sources: list[CustomSourceItem] = Field(default=[])
    source_timeout: int = Field(default=20, ge=1, le=120)
    source_workers: int = Field(default=4, ge=1, le=10)
    linkedin_locations: StrList = Field(
        default=[
            "Chile",
            "Argentina",
            "Spain",
            "Portugal",
            "Poland",
            "United States",
            "Canada",
        ]
    )
    linkedin_max_queries: int = Field(default=7, ge=1, le=50)
    linkedin_max_per_query: int = Field(default=10, ge=1, le=25)
    linkedin_use_boolean: bool = Field(default=False)
    jobicy_geos: StrList = Field(
        default=["chile", "argentina", "spain", "portugal", "poland", "usa", "canada"]
    )
    jobicy_count: int = Field(default=50, ge=1, le=100)
    greenhouse_boards: StrList = Field(default=["greenhouse"])
    greenhouse_max_per_board: int = Field(default=10, ge=1, le=200)
    getonbrd_pages: int = Field(default=2, ge=1, le=20)
    landingjobs_remote: bool = Field(default=True)
    landingjobs_countries: StrList = Field(default=["PT"])
    br_max_queries: int = Field(default=4, ge=1, le=50)
    br_max_per_query: int = Field(default=8, ge=1, le=50)

    # Pontuação
    score_base: int = Field(default=30, ge=-100, le=100)
    seniority_scores: PointsMap = Field(
        default={
            "intern": 0,
            "trainee": 0,
            "entry_level": 0,
            "junior": 25,
            "pleno": 20,
            "senior": -50,
            "staff": -80,
        }
    )
    modality_scores: PointsMap = Field(
        default={"remoto_brasil": 20, "remoto": 20, "hibrido": 10, "presencial": -15}
    )
    area_scores: PointsMap = Field(
        default={
            "mlops": 25,
            "ml_engineering": 25,
            "data_engineering": 25,
            "software_engineering": 20,
            "data_science": 20,
            "ai_engineering": 20,
            "golang": 20,
            "backend": 15,
            "devops_platform": 15,
            "analytics_engineering": 15,
            "data_analyst": 5,
        }
    )
    tech_scores: PointsMap = Field(
        default=dict.fromkeys(
            [
                "Python",
                "Go",
                "Docker",
                "Kubernetes",
                "Airflow",
                "Spark",
                "Databricks",
                "MLflow",
                "Machine Learning",
                "NLP",
                "LLM",
                "MLOps",
                "Data Engineering",
                "Cloud",
                "AWS",
                "GCP",
                "FastAPI",
                "SQL",
                "Kafka",
                "CI/CD",
                "Azure",
                "PostgreSQL",
                "Redis",
            ],
            5,
        )
    )
    tech_default_points: int = Field(default=2, ge=0, le=100)
    tech_cap: int = Field(default=25, ge=0, le=100)
    require_technical_match: bool = Field(default=True)
    min_technologies: int = Field(default=2, ge=1, le=20)
    experience_penalty_years: int = Field(default=8, ge=1, le=50)
    experience_penalty: int = Field(default=15, ge=0, le=100)
    onsite_penalty: int = Field(default=15, ge=0, le=100)
    non_tech_penalty: int = Field(default=20, ge=0, le=100)
    band_excellent: int = Field(default=90, ge=0, le=100)
    band_very_relevant: int = Field(default=75, ge=0, le=100)
    band_relevant: int = Field(default=60, ge=0, le=100)
    band_maybe: int = Field(default=45, ge=0, le=100)

    # Limiares
    score_threshold: int = Field(default=60, ge=0, le=100)
    immediate_threshold: int = Field(default=90, ge=0, le=100)
    immediate_daily_limit: int = Field(default=5, ge=0, le=100)

    # Notificações - Telegram
    telegram_enabled: bool = Field(default=True)
    telegram_bot_token: str | None = Field(default=None)
    telegram_chat_id: str | None = Field(default=None)
    telegram_buttons: bool = Field(default=True)

    # Notificações - Email
    email_enabled: bool = Field(default=True)
    smtp_host: str | None = Field(default=None)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = Field(default=None)
    smtp_password: str | None = Field(default=None)
    smtp_from: str | None = Field(default=None)
    smtp_to: str | None = Field(default=None)

    # LLM - provider: "ollama" | "openai" | "auto" | "disabled"
    llm_provider: Literal["auto", "ollama", "openai", "disabled"] = Field(default="auto")
    llm_enabled: bool = Field(default=True)
    llm_weight: int = Field(default=30, ge=0, le=100, description="Peso do LLM na nota final (%)")
    llm_max_per_run: int = Field(default=30, ge=1, le=500)
    llm_ignore_keeps_heuristic: bool = Field(default=True)
    llm_candidate_profile: str = Field(
        default="Júnior/Pleno em MLOps, Engenharia de Software, Dados e Ciência de Dados",
        min_length=3,
        max_length=2000,
    )

    # Ollama - local (http://localhost:11434) ou cloud (https://ollama.com)
    # Cloud gratuito: crie conta em https://ollama.com,
    # gere API key em https://ollama.com/settings/keys e use
    # OLLAMA_BASE_URL=https://ollama.com + OLLAMA_API_KEY +
    # modelo cloud (ex: gpt-oss:20b-cloud, qwen3-coder:480b-cloud)
    ollama_base_url: str = Field(default="http://localhost:11434")
    ollama_model: str = Field(default="llama3.1:8b")
    ollama_api_key: str | None = Field(
        default=None, description="API key para Ollama Cloud (https://ollama.com)"
    )
    ollama_timeout: int = Field(default=60, ge=1, le=600)

    # OpenAI
    openai_api_key: str | None = Field(default=None)
    openai_model: str = Field(default="gpt-4o-mini")
    openai_base_url: str | None = Field(default=None)

    # Digest
    digest_enabled: bool = Field(default=True)
    digest_time: str = Field(default="08:00")
    digest_limit: int = Field(default=10, ge=1, le=30)

    # Acompanhamento: lembretes e resumo semanal, no horário do digest
    followup_enabled: bool = Field(default=True)
    followup_days: int = Field(default=10, ge=1, le=90)
    weekly_summary_enabled: bool = Field(default=True)
    weekly_summary_day: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = Field(
        default="mon"
    )

    # Scheduler (Fase 5) - APScheduler simples, monólito modular
    scheduler_enabled: bool = Field(default=True)
    scheduler_interval_minutes: int = Field(
        default=60, ge=1, le=10080, description="Intervalo coleta em minutos"
    )
    scheduler_collect_on_start: bool = Field(default=False, description="Executa coleta ao iniciar")

    # Display - data/hora brasileira (config/search_queries.yaml display)
    display_timezone: str = Field(
        default="America/Sao_Paulo", description="IANA timezone p/ notificações"
    )
    display_date_format: str = Field(
        default="%d/%m/%Y às %H:%M", description="strftime p/ Data encontrada"
    )
    display_locale: str = Field(default="pt_BR")

    # Throttling (segundos entre chamadas)
    llm_throttle_seconds: int = Field(default=300, ge=0, le=86400)
    telegram_throttle_seconds: int = Field(default=60, ge=0, le=3600)

    # Observabilidade (Fase 7)
    log_format: str = Field(default="text", description="text ou json")

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_provider(cls, v: object) -> object:
        return v.lower().strip() if isinstance(v, str) else v

    @field_validator("digest_time")
    @classmethod
    def _check_time(cls, v: str) -> str:
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v):
            raise ValueError("use o formato HH:MM")
        return v.zfill(5)

    @field_validator("display_timezone")
    @classmethod
    def _check_timezone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception as e:
            raise ValueError("fuso horário desconhecido") from e
        return v

    @field_validator("ollama_base_url", "openai_base_url")
    @classmethod
    def _check_url(cls, v: str | None) -> str | None:
        if v and not v.strip().startswith(("http://", "https://")):
            raise ValueError("a URL deve começar com http:// ou https://")
        return v.strip() if v else v

    @model_validator(mode="after")
    def _check_order(self) -> "Settings":
        if self.immediate_threshold < self.score_threshold:
            raise ValueError("o limiar de envio imediato não pode ser menor que o score mínimo")
        if not (
            self.band_excellent > self.band_very_relevant > self.band_relevant > self.band_maybe
        ):
            raise ValueError("as faixas de classificação precisam ser decrescentes")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
