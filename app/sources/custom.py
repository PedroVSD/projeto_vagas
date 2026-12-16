"""Fontes adicionadas pelo painel: página de empresa em ATS, feed RSS/Atom ou API JSON."""

from __future__ import annotations

import html
import ipaddress
import json
import logging
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from lxml import etree

from app.core.config import CustomSourceItem, SourceFields
from app.services.deduplication import build_fingerprint
from app.services.normalization import (
    extract_modality,
    extract_seniority,
    extract_technologies,
)
from app.sources.base import JobSource, NormalizedJob, RawJob

logger = logging.getLogger(__name__)

MAX_BYTES = 25_000_000
MAX_JOBS = 500
MAX_DESCRIPTION = 20_000

KIND_LABELS = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "rss": "Feed RSS",
    "json": "API JSON",
}

_ATS_PATTERNS: list[tuple[str, str]] = [
    ("greenhouse", r"^https?://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?!embed)([\w-]+)"),
    ("greenhouse", r"^https?://boards-api(?:\.eu)?\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("lever", r"^https?://(?:jobs|api)(\.eu)?\.lever\.co/(?:v0/postings/)?([\w.-]+)"),
    ("ashby", r"^https?://jobs\.ashbyhq\.com/([\w.%-]+)"),
    ("ashby", r"^https?://api\.ashbyhq\.com/posting-api/job-board/([\w.%-]+)"),
]

# nomes de campo comuns em APIs de vagas, em ordem de preferência
_FIELD_GUESSES: dict[str, list[str]] = {
    "title": ["title", "jobTitle", "job_title", "position", "name", "titulo", "text"],
    "url": ["url", "jobUrl", "job_url", "absolute_url", "applyUrl", "apply_url", "link"]
    + ["hostedUrl", "href"],
    "company": ["company_name", "companyName", "company", "organization", "employer", "empresa"],
    "location": ["location", "candidate_required_location", "jobGeo", "city", "local"],
    "description": ["description", "jobDescription", "content", "body", "descricao", "summary"],
}


class SourceError(RuntimeError):
    """Problema na fonte, com mensagem pronta para mostrar ao usuário."""


def _check_public(request: httpx.Request) -> None:
    """Impede que uma URL (ou redirecionamento) alcance serviços da rede interna."""
    host = request.url.host
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except (socket.gaierror, UnicodeError):
        raise SourceError(f"Endereço não encontrado: {host}") from None
    if not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise SourceError("Endereços da rede interna não são permitidos")


def _download(url: str, timeout: int) -> tuple[bytes, str]:
    """Retorna (conteúdo, URL final)."""
    try:
        with (
            httpx.Client(
                timeout=timeout,
                follow_redirects=True,
                max_redirects=5,
                event_hooks={"request": [_check_public]},
                headers={
                    "User-Agent": "job-finder/0.1",
                    "Accept": "application/json, application/rss+xml, application/xml, */*;q=0.5",
                },
            ) as client,
            client.stream("GET", url) as response,
        ):
            if response.status_code >= 400:
                raise SourceError(f"O site respondeu com erro HTTP {response.status_code}")
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise SourceError("A resposta é grande demais")
            return bytes(body), str(response.url)
    except httpx.TimeoutException:
        raise SourceError("O site demorou demais para responder") from None
    except httpx.HTTPError:
        raise SourceError("Não foi possível conectar ao site") from None


def _parse_xml(body: bytes) -> etree._Element | None:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    try:
        root = etree.fromstring(body.strip(), parser)
    except (etree.XMLSyntaxError, ValueError):
        return None
    if root is None or etree.QName(root).localname.lower() not in ("rss", "feed", "rdf"):
        return None
    return root


def _parse_json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None


def _match_ats(url: str) -> tuple[str, str] | None:
    """Reconhece páginas de carreira. Retorna (tipo, endereço da API)."""
    for kind, pattern in _ATS_PATTERNS:
        m = re.match(pattern, url)
        if not m:
            continue
        if kind == "greenhouse":
            return kind, f"https://boards-api.greenhouse.io/v1/boards/{m[1]}/jobs?content=true"
        if kind == "lever":
            return kind, f"https://api{m[1] or ''}.lever.co/v0/postings/{m[2]}?mode=json"
        return kind, f"https://api.ashbyhq.com/posting-api/job-board/{m[1]}"
    return None


def detect(url: str, timeout: int) -> tuple[str, str]:
    """Descobre o tipo da fonte e o endereço de onde ler as vagas."""
    if ats := _match_ats(url):
        return ats
    body, final_url = _download(url, timeout)
    if ats := _match_ats(final_url):
        return ats
    if _parse_xml(body) is not None:
        return "rss", url
    if _parse_json(body) is not None:
        return "json", url

    # página comum: tenta achar um feed ou um ATS conhecido dentro dela
    soup = BeautifulSoup(body, "lxml")
    feed = soup.select_one(
        'link[type="application/rss+xml"][href], link[type="application/atom+xml"][href]'
    )
    if feed:
        return "rss", urljoin(final_url, str(feed["href"]))
    for tag in soup.select("a[href], iframe[src]"):
        if ats := _match_ats(str(tag.get("href") or tag.get("src"))):
            return ats
    raise SourceError(
        "Não encontrei vagas legíveis nesta página. Use o endereço de um feed RSS, de uma "
        "API JSON ou da página de vagas da empresa no Greenhouse, Lever ou Ashby."
    )


def _text(value: Any) -> str | None:
    """Converte HTML (inclusive escapado) ou valores aninhados em texto simples."""
    if isinstance(value, dict):
        value = next((value[k] for k in ("name", "label", "title", "city") if value.get(k)), None)
    if isinstance(value, list):
        value = ", ".join(filter(None, (_text(v) for v in value)))
    if value is None or value == "":
        return None
    text = html.unescape(str(value))
    if "<" in text:
        text = BeautifulSoup(text, "lxml").get_text("\n", strip=True)
    return text.strip() or None


def _dig(item: Any, path: str) -> Any:
    for part in path.split("."):
        item = item.get(part) if isinstance(item, dict) else None
    return item


def _guess(item: dict, field: str) -> Any:
    return next((item[k] for k in _FIELD_GUESSES[field] if item.get(k)), None)


def _find_items(data: Any, depth: int = 0) -> list[dict]:
    """Localiza a lista de vagas: a primeira lista de objetos com título e link."""
    if isinstance(data, list):
        items = [i for i in data if isinstance(i, dict)]
        if any(_guess(i, "title") and _guess(i, "url") for i in items[:5]):
            return items
    elif isinstance(data, dict) and depth < 4:
        for value in data.values():
            if found := _find_items(value, depth + 1):
                return found
    return []


class CustomSource(JobSource):
    def __init__(self, item: CustomSourceItem, timeout: int = 20):
        self.item = item
        self.name = item.id
        self.timeout = timeout

    def fetch_jobs(self) -> list[RawJob]:
        body, final_url = _download(self.item.api_url, self.timeout)
        if self.item.kind == "rss":
            jobs = self._from_feed(body)
        else:
            data = _parse_json(body)
            if data is None:
                raise SourceError("A fonte não devolveu JSON válido")
            jobs = getattr(self, f"_from_{self.item.kind}")(data)

        raws: dict[str, RawJob] = {}
        for job in jobs:
            title, url = _text(job.get("title")), job.get("url")
            if not title or not url:
                continue
            url = urljoin(final_url, str(url).strip())
            if urlsplit(url).scheme not in ("http", "https"):
                continue
            raws.setdefault(
                url,
                RawJob(
                    external_id=url,
                    title=title,
                    company_name=_text(job.get("company")) or self.item.name,
                    url=url,
                    description=(_text(job.get("description")) or "")[:MAX_DESCRIPTION] or None,
                    location=_text(job.get("location")),
                    raw_payload={"modality": job.get("modality")},
                ),
            )
            if len(raws) >= MAX_JOBS:
                break
        logger.info("Fonte %s: %d vagas", self.name, len(raws))
        return list(raws.values())

    def _from_greenhouse(self, data: Any) -> list[dict]:
        return [
            {
                "title": j.get("title"),
                "url": j.get("absolute_url"),
                "company": j.get("company_name"),
                "location": j.get("location"),
                "description": j.get("content"),
            }
            for j in data.get("jobs", [])
        ]

    def _from_lever(self, data: Any) -> list[dict]:
        return [
            {
                "title": j.get("text"),
                "url": j.get("hostedUrl"),
                "location": (j.get("categories") or {}).get("location"),
                "description": "\n".join(
                    [j.get("descriptionPlain") or ""]
                    + [f"{x.get('text', '')} {x.get('content', '')}" for x in j.get("lists") or []]
                ),
                "modality": j.get("workplaceType"),
            }
            for j in data
            if isinstance(j, dict)
        ]

    def _from_ashby(self, data: Any) -> list[dict]:
        return [
            {
                "title": j.get("title"),
                "url": j.get("jobUrl"),
                "location": j.get("location"),
                "description": j.get("descriptionPlain") or j.get("descriptionHtml"),
                "modality": j.get("workplaceType") or ("remote" if j.get("isRemote") else None),
            }
            for j in data.get("jobs", [])
            if j.get("isListed", True)
        ]

    def _from_json(self, data: Any) -> list[dict]:
        fields = self.item.fields or SourceFields()
        if fields.items:
            found = _dig(data, fields.items)
            items = [i for i in found if isinstance(i, dict)] if isinstance(found, list) else []
        elif fields.title and isinstance(data, list):
            items = [i for i in data if isinstance(i, dict)]
        else:
            items = _find_items(data)
        if not items:
            raise SourceError(
                "Não encontrei a lista de vagas neste JSON. Informe os campos manualmente."
            )
        return [
            {
                name: _dig(item, path) if (path := getattr(fields, name)) else _guess(item, name)
                for name in _FIELD_GUESSES
            }
            for item in items
        ]

    def _from_feed(self, body: bytes) -> list[dict]:
        root = _parse_xml(body)
        if root is None:
            raise SourceError("A fonte não devolveu um feed RSS válido")
        jobs = []
        for entry in root.iter("{*}item", "{*}entry"):
            values: dict[str, str] = {}
            for child in entry:
                if not isinstance(child.tag, str):
                    continue
                name = etree.QName(child).localname.lower()
                value = "".join(child.itertext()).strip()
                if name == "link" and child.get("href"):
                    if child.get("rel", "alternate") != "alternate":
                        continue
                    value = child.get("href")
                if value:
                    values.setdefault(name, value)
            jobs.append(
                {
                    "title": values.get("title"),
                    "url": values.get("link") or values.get("guid") or values.get("id"),
                    "company": values.get("company") or values.get("creator"),
                    "location": values.get("location") or values.get("region"),
                    "description": values.get("encoded")
                    or values.get("description")
                    or values.get("content")
                    or values.get("summary"),
                }
            )
        return jobs

    def normalize_job(self, raw: RawJob) -> NormalizedJob:
        declared = re.sub(r"[^a-z]", "", str(raw.raw_payload.get("modality") or "").lower())
        modality = {"remote": "remoto", "hybrid": "hibrido", "onsite": "presencial"}.get(declared)
        # título e local dizem mais do que a descrição, que cita "remote" em outros contextos
        modality = (
            modality
            or extract_modality(f"{raw.title} {raw.location or ''}")
            or extract_modality(None, raw.description)
        )
        text = f"{raw.title} {raw.description or ''}"
        return NormalizedJob(
            title=raw.title,
            company_name=raw.company_name,
            url=raw.url,
            description=raw.description,
            location=raw.location,
            modality=modality,
            seniority=extract_seniority(raw.title, raw.description),
            technologies=extract_technologies(text),
            raw_payload=raw.raw_payload,
            fingerprint=build_fingerprint(
                raw.company_name, raw.title, raw.location, raw.url, raw.description
            ),
        )
