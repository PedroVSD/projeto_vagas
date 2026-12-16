"""Fontes adicionadas pelo painel."""

import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import CustomSourceItem
from app.main import app
from app.sources import custom
from app.sources.custom import CustomSource, SourceError, detect

FEED = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Vagas</title>
<item><title>Junior Python Developer</title><link>https://x.test/1</link>
<description>&lt;p&gt;Python, 100% remote&lt;/p&gt;</description></item>
<item><title>Sem link</title></item></channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Dev</title>
<link rel="edit" href="https://x.test/edit"/><link href="https://x.test/2"/>
<summary>SQL</summary></entry></feed>"""
NESTED = (
    b'{"meta": {"n": 1}, "data": {"vagas": [{"position": "Pleno Data Engineer", '
    b'"apply_url": "/v/9", "company": {"name": "Acme"}}]}}'
)


@pytest.fixture
def web(monkeypatch):
    """Internet falsa: dicionário URL -> resposta."""
    pages: dict[str, bytes | httpx.Response] = {}
    real = httpx.Client

    def handler(request):
        page = pages.get(str(request.url), httpx.Response(404))
        return page if isinstance(page, httpx.Response) else httpx.Response(200, content=page)

    def client(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    def resolve(host, *_):
        ip = "10.0.0.5" if host in ("db", "interno.test") else "93.184.216.34"
        return [(socket.AF_INET, None, None, "", (ip, 0))]

    monkeypatch.setattr(custom.httpx, "Client", client)
    monkeypatch.setattr(custom.socket, "getaddrinfo", resolve)
    return pages


def source(kind, url="https://x.test/feed", **extra):
    return CustomSource(
        CustomSourceItem(id="custom-t", name="Teste", url=url, api_url=url, kind=kind, **extra)
    )


@pytest.mark.parametrize(
    ("url", "kind", "api"),
    [
        ("https://boards.greenhouse.io/gitlab", "greenhouse", "boards/gitlab/jobs"),
        ("https://job-boards.greenhouse.io/gitlab/jobs/1", "greenhouse", "boards/gitlab/jobs"),
        ("https://jobs.lever.co/acme/123", "lever", "api.lever.co/v0/postings/acme?"),
        ("https://jobs.eu.lever.co/acme", "lever", "api.eu.lever.co/v0/postings/acme?"),
        ("https://jobs.ashbyhq.com/ramp", "ashby", "job-board/ramp"),
    ],
)
def test_detects_ats(url, kind, api):
    found, api_url = detect(url, 5)
    assert found == kind and api in api_url


def test_detects_feed_json_and_pages(web):
    web["https://x.test/feed"] = FEED
    web["https://x.test/api"] = NESTED
    web["https://x.test/blog"] = b'<html><link type="application/rss+xml" href="/feed"></html>'
    web["https://x.test/jobs"] = b'<html><a href="https://jobs.lever.co/acme">Vagas</a></html>'
    web["https://x.test/nada"] = b"<html><p>oi</p></html>"
    assert detect("https://x.test/feed", 5)[0] == "rss"
    assert detect("https://x.test/api", 5)[0] == "json"
    assert detect("https://x.test/blog", 5) == ("rss", "https://x.test/feed")
    assert detect("https://x.test/jobs", 5)[0] == "lever"
    with pytest.raises(SourceError, match="Não encontrei vagas"):
        detect("https://x.test/nada", 5)


def test_reads_rss_and_atom(web):
    web["https://x.test/feed"] = FEED
    src = source("rss")
    (raw,) = src.fetch_jobs()
    job = src.normalize_job(raw)
    assert (job.company_name, job.modality, job.seniority) == ("Teste", "remoto", "junior")
    assert "<p>" not in job.description and "Python" in job.technologies
    web["https://x.test/feed"] = ATOM
    assert source("rss").fetch_jobs()[0].url == "https://x.test/2"


def test_reads_json_automatically_and_with_fields(web):
    web["https://x.test/feed"] = NESTED
    (raw,) = source("json").fetch_jobs()
    assert (raw.title, raw.company_name) == ("Pleno Data Engineer", "Acme")
    assert raw.url == "https://x.test/v/9"

    web["https://x.test/feed"] = b'{"r": [{"cargo": {"n": "Dev"}, "onde": "https://x.test/7"}]}'
    with pytest.raises(SourceError):
        source("json").fetch_jobs()
    fields = {"items": "r", "title": "cargo.n", "url": "onde"}
    assert source("json", fields=fields).fetch_jobs()[0].title == "Dev"


@pytest.mark.parametrize("url", ["http://db:5432/", "http://interno.test/x"])
def test_internal_addresses_are_blocked(web, url):
    with pytest.raises(SourceError, match="rede interna"):
        detect(url, 5)


def test_redirect_to_internal_is_blocked(web):
    web["https://x.test/r"] = httpx.Response(302, headers={"location": "http://interno.test/x"})
    with pytest.raises(SourceError, match="rede interna"):
        detect("https://x.test/r", 5)


def test_xml_entities_are_not_expanded(web):
    web["https://x.test/feed"] = (
        b'<!DOCTYPE r [<!ENTITY e SYSTEM "file:///etc/passwd">]><rss><channel><item>'
        b"<title>T &e;</title><link>https://x.test/1</link></item></channel></rss>"
    )
    assert "root:" not in source("rss").fetch_jobs()[0].title


def test_api_lifecycle(db, web):
    client = TestClient(app)
    web["https://x.test/feed"] = FEED
    new = {"name": "Minha Fonte É", "url": "https://x.test/feed"}

    tested = client.post("/sources/custom/test", json=new).json()
    assert (tested["kind"], tested["collected"]) == ("Feed RSS", 1)
    assert all(not s["custom"] for s in client.get("/sources").json()["sources"])

    name = client.post("/sources/custom", json=new).json()["name"]
    assert name == "custom-minha-fonte-e"
    assert client.post("/sources/custom", json=new).status_code == 422  # repetida

    result = client.post(f"/sources/ingest/{name}").json()
    assert result["new"] + result["duplicates"] == 1
    job = client.get("/jobs?match=high").json()["items"]
    low = client.get("/jobs?match=low").json()["items"]
    everything = client.get("/jobs").json()["items"]
    assert len(job) + len(low) <= 1 and everything[0]["source_name"] == name
    assert everything[0]["final_score"] is not None

    from app.sources.registry import active_sources

    assert name in active_sources()
    assert client.patch(f"/sources/{name}", json={"enabled": False}).status_code == 200
    assert name not in active_sources()
    client.patch("/sources/remoteok", json={"enabled": False})
    assert "remoteok" not in active_sources()

    assert client.delete(f"/sources/custom/{name}").status_code == 204
    assert client.delete("/sources/custom/remoteok").status_code == 404
    assert client.get("/jobs").json()["total"] == 1
    assert (
        client.post("/sources/custom", json={"name": "x", "url": "ftp://a.b/c"}).status_code == 422
    )
