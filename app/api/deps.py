import secrets
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import get_settings
from app.core.database import get_db

_bearer = HTTPBearer(auto_error=False, description="Valor de API_TOKEN no .env")


def require_access(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> None:
    """Exige o token, se configurado, e barra escrita disparada por outros sites."""
    settings = get_settings()

    origin = request.headers.get("origin")
    if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
        same_origin = urlsplit(origin).netloc == request.headers.get("host")
        if not same_origin and origin not in settings.cors_origins:
            raise HTTPException(403, "Origem não permitida")

    if settings.api_token:
        given = credentials.credentials if credentials else ""
        if not secrets.compare_digest(given.encode(), settings.api_token.encode()):
            raise HTTPException(
                401, "Token de acesso ausente ou inválido", {"WWW-Authenticate": "Bearer"}
            )


__all__ = ["get_db", "require_access"]
