"""Registry de fontes - adicionar/remover fontes sem modificar pipeline."""

from __future__ import annotations

from app.core.config import CustomSourceItem
from app.core.runtime_config import get_config
from app.sources.academia import AcademiaSource
from app.sources.arbeitnow import ArbeitnowSource
from app.sources.base import JobSource
from app.sources.ciadetalentos import CiaDeTalentosSource
from app.sources.custom import CustomSource
from app.sources.eureca import EurecaSource
from app.sources.getonbrd import GetOnBoardSource
from app.sources.greenhouse import GreenhouseSource
from app.sources.gupy import GupySource
from app.sources.jobicy import JobicySource
from app.sources.landingjobs import LandingJobsSource
from app.sources.linkedin import EXPERIENCE_CODES, WORKPLACE_CODES, LinkedinSource
from app.sources.programathor import ProgramathorSource
from app.sources.remoteok import RemoteOkSource
from app.sources.vagas import VagasSource
from app.sources.weworkremotely import WeWorkRemotelySource

# nome -> (descrição, grupo)
SOURCE_INFO: dict[str, tuple[str, str]] = {
    "linkedin": ("LinkedIn, vagas públicas por país", "Internacional"),
    "greenhouse": ("Greenhouse, páginas de carreira de empresas escolhidas", "Internacional"),
    "jobicy": ("Jobicy, vagas remotas por país", "Internacional"),
    "getonbrd": ("Get on Board, tecnologia na América Latina", "Internacional"),
    "remoteok": ("Remote OK, vagas remotas globais", "Internacional"),
    "weworkremotely": ("We Work Remotely, vagas remotas globais", "Internacional"),
    "landingjobs": ("Landing.jobs, tecnologia em Portugal e remoto", "Internacional"),
    "arbeitnow": ("Arbeitnow, vagas na Europa e remotas", "Internacional"),
    "vagas": ("Vagas.com.br", "Brasil"),
    "eureca": ("Eureca, estágio e trainee", "Brasil"),
    "ciadetalentos": ("Cia de Talentos, estágio e trainee", "Brasil"),
    "academia": ("Academia, páginas de estágio de universidades e empresas", "Brasil"),
    "gupy": ("Gupy, portal de vagas brasileiro", "Brasil"),
    "programathor": ("Programathor, vagas de tecnologia", "Brasil"),
}
SOURCE_NAMES: list[str] = list(SOURCE_INFO)


def _custom_sources() -> dict[str, CustomSourceItem]:
    return {item.id: item for item in get_config().custom_sources}


def known_sources() -> list[str]:
    """Fontes de fábrica + adicionadas pelo painel."""
    return [*SOURCE_NAMES, *_custom_sources()]


def active_sources() -> list[str]:
    """Fontes que participam da coleta automática."""
    builtin = [n for n in get_config().enabled_sources if n in SOURCE_INFO]
    return builtin + [i.id for i in _custom_sources().values() if i.enabled]


def build_source(name: str) -> JobSource:
    """Cria a fonte com as opções atuais da configuração."""
    cfg = get_config()
    timeout = cfg.source_timeout
    br = {
        "timeout": timeout,
        "max_queries": cfg.br_max_queries,
        "max_per_query": cfg.br_max_per_query,
    }
    match name:
        case "linkedin":
            levels = {EXPERIENCE_CODES[s] for s in cfg.accepted_seniorities}
            places = {WORKPLACE_CODES[m] for m in cfg.accepted_modalities}
            return LinkedinSource(
                timeout=timeout,
                max_per_query=cfg.linkedin_max_per_query,
                max_queries=cfg.linkedin_max_queries,
                locations=cfg.linkedin_locations,
                experience=",".join(sorted(levels or set(EXPERIENCE_CODES.values()))),
                workplace=",".join(sorted(places or set(WORKPLACE_CODES.values()))),
                use_boolean=cfg.linkedin_use_boolean,
            )
        case "greenhouse":
            return GreenhouseSource(
                boards=cfg.greenhouse_boards,
                timeout=timeout,
                max_per_board=cfg.greenhouse_max_per_board,
            )
        case "jobicy":
            return JobicySource(geos=cfg.jobicy_geos, count=cfg.jobicy_count, timeout=timeout)
        case "getonbrd":
            return GetOnBoardSource(timeout=timeout, pages=cfg.getonbrd_pages)
        case "landingjobs":
            queries: list[dict] = [{"remote": "true", "limit": 100}] * cfg.landingjobs_remote
            queries += [{"countries": c, "limit": 100} for c in cfg.landingjobs_countries]
            return LandingJobsSource(timeout=timeout, queries=queries)
        case "remoteok":
            return RemoteOkSource(timeout=timeout)
        case "weworkremotely":
            return WeWorkRemotelySource(timeout=timeout)
        case "arbeitnow":
            return ArbeitnowSource(timeout=timeout)
        case "vagas":
            return VagasSource(**br)
        case "gupy":
            return GupySource(**br)
        case "programathor":
            return ProgramathorSource(**br)
        case "eureca":
            return EurecaSource(timeout=timeout)
        case "ciadetalentos":
            return CiaDeTalentosSource(timeout=timeout)
        case "academia":
            return AcademiaSource(timeout=timeout)
    if item := _custom_sources().get(name):
        return CustomSource(item, timeout=timeout)
    raise KeyError(name)


def get_enabled_sources(names: list[str] | None = None) -> list[JobSource]:
    """Fontes pedidas ou, sem nomes, as ativadas na configuração."""
    known = set(known_sources())
    return [build_source(n) for n in (active_sources() if names is None else names) if n in known]


def get_source_by_name(name: str) -> JobSource | None:
    return build_source(name) if name in known_sources() else None
