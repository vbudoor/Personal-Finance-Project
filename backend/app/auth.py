from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from threading import Lock
from typing import Any
from uuid import uuid4

import httpx
from fastapi import Cookie, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .database import get_engine


bearer = HTTPBearer(auto_error=False)
_jwks_cache: dict[str, Any] = {"keys": [], "expires_at": 0}
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TOKEN_TTL_SECONDS = 60 * 60 * 24 * 30


class AuthStore:
    def __init__(self, database_url: str | None = None):
        self.database_url = database_url
        self._schema_initialized = False
        self._schema_lock = Lock()

    def initialize(self) -> None:
        if self._schema_initialized:
            return
        with self._schema_lock:
            if self._schema_initialized:
                return
            engine = get_engine(self.database_url)
            binary_type = "BYTEA" if engine.dialect.name == "postgresql" else "BLOB"
            with engine.begin() as connection:
                connection.execute(
                    text(
                        f"""
                        CREATE TABLE IF NOT EXISTS users (
                            id TEXT PRIMARY KEY,
                            email TEXT NOT NULL UNIQUE,
                            name TEXT NOT NULL,
                            password_salt {binary_type} NOT NULL,
                            password_hash {binary_type} NOT NULL,
                            session_id TEXT NOT NULL UNIQUE
                        )
                        """
                    )
                )
                connection.execute(
                    text(
                        """
                        CREATE TABLE IF NOT EXISTS auth_tokens (
                            token_hash TEXT PRIMARY KEY,
                            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                            expires_at DOUBLE PRECISION NOT NULL
                        )
                        """
                    )
                )
            self._schema_initialized = True

    @staticmethod
    def _password_hash(password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def register(self, email: str, name: str, password: str) -> tuple[dict[str, str], str]:
        normalized_email = email.strip().lower()
        clean_name = name.strip()
        if not _EMAIL_PATTERN.fullmatch(normalized_email):
            raise ValueError("Enter a valid email address.")
        if not clean_name or len(clean_name) > 100:
            raise ValueError("Name must contain between 1 and 100 characters.")
        if len(password) < 8 or len(password) > 128:
            raise ValueError("Password must contain between 8 and 128 characters.")

        user_id = str(uuid4())
        session_id = str(uuid4())
        salt = secrets.token_bytes(16)
        password_hash = self._password_hash(password, salt)
        token = secrets.token_urlsafe(32)
        self.initialize()
        try:
            with get_engine(self.database_url).begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO users (id, email, name, password_salt, password_hash, session_id)
                        VALUES (:id, :email, :name, :password_salt, :password_hash, :session_id)
                        """
                    ),
                    {
                        "id": user_id,
                        "email": normalized_email,
                        "name": clean_name,
                        "password_salt": salt,
                        "password_hash": password_hash,
                        "session_id": session_id,
                    },
                )
                connection.execute(
                    text(
                        "INSERT INTO auth_tokens (token_hash, user_id, expires_at) "
                        "VALUES (:token_hash, :user_id, :expires_at)"
                    ),
                    {
                        "token_hash": self._token_hash(token),
                        "user_id": user_id,
                        "expires_at": time.time() + _TOKEN_TTL_SECONDS,
                    },
                )
        except IntegrityError as error:
            raise ValueError("An account with this email already exists.") from error
        return {"id": user_id, "email": normalized_email, "name": clean_name, "session_id": session_id}, token

    def login(self, email: str, password: str) -> tuple[dict[str, str], str]:
        normalized_email = email.strip().lower()
        self.initialize()
        with get_engine(self.database_url).begin() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT id, email, name, password_salt, password_hash, session_id
                    FROM users WHERE email = :email
                    """
                ),
                {"email": normalized_email},
            ).fetchone()
        if row is None:
            raise ValueError("Email or password is incorrect.")
        user_id, saved_email, name, salt, saved_hash, session_id = row
        if not hmac.compare_digest(self._password_hash(password, salt), saved_hash):
            raise ValueError("Email or password is incorrect.")
        token = secrets.token_urlsafe(32)
        with get_engine(self.database_url).begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO auth_tokens (token_hash, user_id, expires_at) "
                    "VALUES (:token_hash, :user_id, :expires_at)"
                ),
                {
                    "token_hash": self._token_hash(token),
                    "user_id": user_id,
                    "expires_at": time.time() + _TOKEN_TTL_SECONDS,
                },
            )
        return {"id": user_id, "email": saved_email, "name": name, "session_id": session_id}, token

    def get_user(self, token: str) -> dict[str, str] | None:
        self.initialize()
        with get_engine(self.database_url).begin() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT users.id, users.email, users.name, users.session_id
                    FROM auth_tokens
                    JOIN users ON users.id = auth_tokens.user_id
                    WHERE auth_tokens.token_hash = :token_hash AND auth_tokens.expires_at > :now
                    """
                ),
                {"token_hash": self._token_hash(token), "now": time.time()},
            ).fetchone()
        if row is None:
            return None
        return {"id": row[0], "email": row[1], "name": row[2], "session_id": row[3]}

    def revoke(self, token: str) -> None:
        self.initialize()
        with get_engine(self.database_url).begin() as connection:
            connection.execute(
                text("DELETE FROM auth_tokens WHERE token_hash = :token_hash"),
                {"token_hash": self._token_hash(token)},
            )


auth_store = AuthStore()


def auth_enabled() -> bool:
    return os.getenv("AUTH0_ENABLED", "false").lower() in {"1", "true", "yes", "on"} and bool(
        os.getenv("AUTH0_DOMAIN")
    )


async def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    auth_cookie: str | None = Cookie(default=None, alias="penny_access_token"),
) -> str | None:
    token = credentials.credentials if credentials and credentials.scheme.lower() == "bearer" else auth_cookie
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Please log in to continue.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = auth_store.get_user(token)
    if user is not None:
        return user["id"]
    if not auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your login has expired. Please log in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    domain = os.environ["AUTH0_DOMAIN"].removeprefix("https://").rstrip("/")
    audience = os.getenv("AUTH0_AUDIENCE")
    if not audience:
        raise HTTPException(status_code=503, detail="AUTH0_AUDIENCE is required when Auth0 is enabled.")
    try:
        jwks = await _get_jwks(domain)
    except (ValueError, httpx.HTTPError) as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Auth0 token validation is temporarily unavailable.",
        ) from error
    try:
        header = jwt.get_unverified_header(token)
        signing_key = next(
            (key for key in jwks if key.get("kid") == header.get("kid")),
            None,
        )
        if signing_key is None:
            raise JWTError("Signing key was not found.")
        payload = jwt.decode(
            token,
            signing_key,
            algorithms=["RS256"],
            audience=audience,
            issuer=f"https://{domain}/",
        )
        return str(payload["sub"])
    except (JWTError, KeyError, TypeError, ValueError) as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The supplied access token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from error


async def _get_jwks(domain: str) -> list[dict[str, Any]]:
    now = time.monotonic()
    if _jwks_cache["expires_at"] > now and _jwks_cache["domain"] == domain:
        return _jwks_cache["keys"]
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(f"https://{domain}/.well-known/jwks.json")
        response.raise_for_status()
    keys = response.json().get("keys", [])
    if not keys:
        raise ValueError("Auth0 returned no signing keys.")
    _jwks_cache.update(keys=keys, expires_at=now + 3600, domain=domain)
    return keys
