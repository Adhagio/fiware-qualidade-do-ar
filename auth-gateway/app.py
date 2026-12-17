import os
from datetime import datetime, timedelta, timezone

import httpx
import jwt
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel

ORION_URL = os.getenv("ORION_URL", "http://orion-ld:1026")
AI_URL = os.getenv("AI_URL", "http://ai-service:8001")
JWT_SECRET = os.getenv("JWT_SECRET", "dev-secret-change-me")
AUTH_USER = os.getenv("AUTH_USER", "demo")
AUTH_PASS = os.getenv("AUTH_PASS", "demo")
TOKEN_EXPIRE_MINUTES = int(os.getenv("TOKEN_EXPIRE_MINUTES", "120"))
JWT_ALG = "HS256"

app = FastAPI(title="Auth Gateway - Qualidade do Ar")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class Login(BaseModel):
    username: str
    password: str


def create_token(username: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": username,
        "iat": now,
        "exp": now + timedelta(minutes=TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


def verify_token(request: Request) -> dict:
    auth = request.headers.get("Authorization") or request.headers.get("authorization")
    if not auth or not auth.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Token ausente. Envie Authorization: Bearer <token>",
        )
    token = auth.split(" ", 1)[1].strip()
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expirado")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Token inválido")


@app.get("/health")
def health():
    return {"status": "ok", "service": "auth-gateway"}


@app.post("/auth/token")
def login(body: Login):
    if body.username != AUTH_USER or body.password != AUTH_PASS:
        raise HTTPException(status_code=401, detail="Credenciais inválidas")
    token = create_token(body.username)
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": TOKEN_EXPIRE_MINUTES * 60,
    }


async def _proxy(request: Request, base_url: str, path: str) -> Response:
    target = f"{base_url}/{path.lstrip('/')}"
    if request.url.query:
        target += "?" + request.url.query
    headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in ("host", "content-length", "authorization")
    }
    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.request(
                request.method, target, headers=headers, content=body
            )
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao chamar serviço: {exc}")

    resp_headers = {
        k: v
        for k, v in resp.headers.items()
        if k.lower()
        not in (
            "content-encoding",
            "transfer-encoding",
            "connection",
            "content-length",
            "content-type",
        )
    }
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        headers=resp_headers,
        media_type=resp.headers.get("content-type"),
    )


@app.api_route(
    "/ai/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)
async def ai_proxy(request: Request, path: str):
    if request.method == "OPTIONS":
        return Response(status_code=200)
    verify_token(request)
    return await _proxy(request, AI_URL, path)


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)
async def orion_proxy(request: Request, path: str):
    if request.method == "OPTIONS":
        return Response(status_code=200)
    if path in ("health",) or path.startswith("auth/"):
        raise HTTPException(status_code=404, detail="Rota não encontrada")
    verify_token(request)
    return await _proxy(request, ORION_URL, path)