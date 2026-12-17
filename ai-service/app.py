import json
import os
import re

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

CRATE_URL = os.getenv("CRATE_URL", "http://crate:4200")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")

app = FastAPI(title="AI Service - Qualidade do Ar")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def crate_sql(stmt: str):
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(f"{CRATE_URL}/_sql", json={"stmt": stmt})
            if r.status_code != 200:
                return None, f"{r.status_code} {r.text[:300]}"
            return r.json(), None
    except Exception as exc:
        return None, str(exc)


def extract_json(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start:end + 1]
    return text


def latest_by_entity(rows: list, cols: list) -> dict:
    if not rows or not cols:
        return {}
    eid_idx = cols.index("entity_id") if "entity_id" in cols else 0
    latest = {}
    for row in rows:
        eid = row[eid_idx]
        if eid not in latest:
            latest[eid] = {c: v for c, v in zip(cols, row) if v is not None}
    return latest


def build_prompt(latest: dict) -> tuple:
    system_prompt = """Você é um analista técnico de qualidade do ar urbano.
Analise SOMENTE os dados fornecidos no JSON a seguir.

REGRAS OBRIGATÓRIAS:
1. Não invente valores, estações, datas ou eventos que não estejam no JSON.
2. Cite explicitamente os valores numéricos usados na justificativa.
3. Se algum dado estiver ausente, escreva "dados insuficientes" na respectiva seção.
4. Responda EXCLUSIVAMENTE em JSON válido (sem markdown, sem texto antes ou depois), no schema:

{
  "risco": "baixo | moderado | alto | critico",
  "estacoes_criticas": ["id ou nome da estação", "..."],
  "justificativa_numerica": "explicação concisa com valores citados",
  "recomendacoes": ["ação 1", "ação 2"],
  "limitacoes": "limitações da análise (janela de tempo, sensores, etc.)"
}"""

    user_prompt = f"""Última leitura de cada estação de monitoramento (JSON):
{json.dumps(latest, ensure_ascii=False, indent=2)}

LIMITES DE REFERÊNCIA (OMS 24h):
- PM2.5: 15 µg/m³
- PM10: 45 µg/m³
- NO2: 25 µg/m³

CLASSIFICAÇÃO DE RISCO:
- baixo: todos os poluentes abaixo dos limites em todas as estações
- moderado: até 1 poluente acima do limite em 1 estação
- alto: 2+ poluentes acima do limite OU 2+ estações com pelo menos 1 poluente acima
- critico: PM2.5 > 50 µg/m³ em qualquer estação

Analise os dados e retorne APENAS o JSON no schema solicitado."""
    return system_prompt, user_prompt


def fallback_analysis(latest: dict) -> dict:
    criticas = []
    alertas = []
    for eid, row in latest.items():
        pm25 = row.get("pm25") or 0
        pm10 = row.get("pm10") or 0
        no2 = row.get("no2") or 0
        if pm25 > 50:
            criticas.append(f"{eid} (PM25={pm25})")
        elif pm25 > 15 or pm10 > 45 or no2 > 25:
            alertas.append(f"{eid} (PM25={pm25}, PM10={pm10}, NO2={no2})")

    if criticas:
        risco = "critico"
        estacoes = criticas + alertas
    elif len(alertas) >= 2:
        risco = "alto"
        estacoes = alertas
    elif alertas:
        risco = "moderado"
        estacoes = alertas
    else:
        risco = "baixo"
        estacoes = []

    return {
        "engine": "fallback-deterministico",
        "aviso": "LLM_API_KEY não configurada. Configure para obter análise via IA generativa.",
        "risco": risco,
        "estacoes_criticas": estacoes,
        "justificativa_numerica": (
            f"Análise baseada em {len(latest)} estações. "
            f"Referências OMS: PM25>15, PM10>45, NO2>25. "
            f"Encontradas {len(alertas)} em alerta e {len(criticas)} críticas."
        ),
        "recomendacoes": [
            "Configurar LLM_API_KEY (ex: Groq/OpenAI) para análise via IA.",
            "Acompanhar estações em alerta.",
        ],
        "limitacoes": "Análise determinística sem LLM.",
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "ai-service",
        "llm_configured": bool(LLM_API_KEY),
        "model": LLM_MODEL if LLM_API_KEY else None,
    }


@app.get("/history")
async def history(limit: int = Query(default=50, ge=1, le=500)):
    stmt = (
        "SELECT entity_id, pm25, pm10, no2, time_index "
        "FROM mtopeniot.etairqualityobserved "
        f"ORDER BY time_index DESC LIMIT {int(limit)}"
    )
    data, err = await crate_sql(stmt)
    if err:
        return {"rows": [], "cols": [], "error": err}
    return {
        "rows": data.get("rows", []),
        "cols": data.get("cols", []),
        "rowcount": data.get("rowcount", 0),
    }


@app.get("/prompt")
async def prompt_preview():
    stmt = (
        "SELECT entity_id, pm25, pm10, no2, time_index "
        "FROM mtopeniot.etairqualityobserved "
        "ORDER BY time_index DESC LIMIT 200"
    )
    data, err = await crate_sql(stmt)
    if err:
        raise HTTPException(status_code=500, detail=f"Erro no CrateDB: {err}")
    latest = latest_by_entity(data.get("rows", []), data.get("cols", []))
    if not latest:
        raise HTTPException(status_code=400, detail="Sem dados no histórico")
    system_prompt, user_prompt = build_prompt(latest)
    return {
        "system": system_prompt,
        "user": user_prompt,
        "stations_count": len(latest),
    }


@app.post("/analyze")
async def analyze():
    stmt = (
        "SELECT entity_id, pm25, pm10, no2, time_index "
        "FROM mtopeniot.etairqualityobserved "
        "ORDER BY time_index DESC LIMIT 200"
    )
    data, err = await crate_sql(stmt)
    if err:
        raise HTTPException(status_code=500, detail=f"Erro no CrateDB: {err}")

    rows = data.get("rows", [])
    cols = data.get("cols", [])
    if not rows:
        raise HTTPException(
            status_code=400,
            detail="Sem dados históricos. Verifique o simulador e a subscription.",
        )

    latest = latest_by_entity(rows, cols)
    system_prompt, user_prompt = build_prompt(latest)

    if LLM_API_KEY:
        try:
            url = LLM_BASE_URL.rstrip("/") + "/chat/completions"
            payload = {
                "model": LLM_MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 3000,
                "reasoning_effort": "low",
            }
            headers = {
                "Authorization": f"Bearer {LLM_API_KEY}",
                "Content-Type": "application/json",
            }
            async with httpx.AsyncClient(timeout=60.0) as client:
                r = await client.post(url, headers=headers, json=payload)
                r.raise_for_status()
                content = r.json()["choices"][0]["message"]["content"]

            try:
                analysis = json.loads(extract_json(content))
                analysis["engine"] = "llm"
                analysis["model"] = LLM_MODEL
                analysis["stations_analyzed"] = len(latest)
                analysis["prompt_system"] = system_prompt
                analysis["prompt_user"] = user_prompt
                return analysis
            except Exception as exc:
                return {
                    "engine": "llm-raw",
                    "model": LLM_MODEL,
                    "raw": content,
                    "parse_error": str(exc),
                    "prompt_system": system_prompt,
                    "prompt_user": user_prompt,
                }
        except Exception as exc:
            fallback = fallback_analysis(latest)
            fallback["llm_error"] = str(exc)
            return fallback

    return fallback_analysis(latest)