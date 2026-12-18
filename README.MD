# FIWARE — Monitoramento de Qualidade do Ar Urbano (NGSI-LD)

Sistema de monitoramento da qualidade do ar em Natal/RN com Generic Enablers (GEs) do FIWARE, modelagem NGSI-LD, segurança JWT, histórico persistido, visualização no Grafana e análise via LLM.

## Arquitetura

```text
Simulador (3 estações)
  │ HTTP + JWT
  ▼
Auth Gateway (:1026 externo → :8000 interno)
  ├──► Orion-LD (:1026 interno) ──► MongoDB (:27017)
  │        │
  │        └── Subscription (normalized, fiware-service: openiot)
  │                 ▼
  │            QuantumLeap (:8668) ──► CrateDB (:4200 HTTP / :5432 PG)
  │                                        ▲
  └──► AI Service (:8001 interno) ─────────┘
            │
            └──► LLM API externa (HTTPS)
CrateDB ──► Grafana (:3000) [Geomap + séries temporais]
```

Fluxo: `Simulador → Auth Gateway → Orion-LD → Subscription → QuantumLeap → CrateDB → Grafana / AI Service`.

## Serviços e Portas

| Serviço | URL / Porta no host | Acesso |
|---|---|---|
| Auth Gateway | `http://localhost:1026` | Público (JWT; exceto `/health`, `/auth/token`) |
| Grafana | `http://localhost:3000` | Público |
| CrateDB | `http://localhost:4200` / `5432` | Público |
| QuantumLeap | `http://localhost:8668/health` | Público |
| Orion-LD | `1026` (interna) | Restrito à rede Docker |
| AI Service | `8001` (interna) | Via Gateway (`/ai/*`) |
| Simulador | — | Container em background |

## Execução

1. Configure `.env` a partir de `.env.example` (defina `LLM_API_KEY` para usar LLM real).
2. Suba o ambiente:

```bash
docker compose up -d --build
```

Parada (preservando volumes):

```bash
docker compose down
```

> Não usar `docker compose down -v` para não apagar o histórico do MongoDB/CrateDB/Grafana.

## Data Models (NGSI-LD / Smart Data Models)

Todos seguem `@context`, `id`, `type`, `Property`, `GeoProperty` e `Relationship`:

- **`PointOfInterest`**: estação física de monitoramento (`GeoProperty: location`).
- **`AirQualityObserved`**: `PM25`, `PM10`, `NO2`, temperatura e umidade; relação `refPointOfInterest`.
- **`WeatherObserved`**: temperatura, umidade, `windSpeed`, `precipitation`; relação `refPointOfInterest`.
- **`Alert`**: `severity` (`baixo|moderado|alto|critico`), `description`; relações `refObserved` e `refPointOfInterest`.

> `PM2.5` é representado como `PM25` por compatibilidade de mapeamento no CrateDB/QuantumLeap.

## Segurança (JWT)

Autenticação via `POST /auth/token`. Rotas `/ngsi-ld/*` e `/ai/*` exigem `Authorization: Bearer <token>`.

```bash
# Obter token
curl -X POST http://localhost:1026/auth/token \
  -H "Content-Type: application/json" \
  -d '{"username":"demo","password":"demo"}'

# Sem token → 401 Unauthorized
curl -i "http://localhost:1026/ngsi-ld/v1/entities?type=AirQualityObserved"

# Com token → 200 OK
curl -H "Authorization: Bearer <TOKEN>" \
  "http://localhost:1026/ngsi-ld/v1/entities?type=AirQualityObserved"
```

## Ingestão e Histórico

- O simulador autentica no gateway, renova o token automaticamente em caso de `401` e envia upserts a cada `INTERVAL` segundos para as estações **Centro**, **Ponta Negra** e **Alecrim**.
- A subscription `urn:ngsi-ld:Subscription:historical-unified` notifica o QuantumLeap em `http://quantumleap:8668/v2/notify` (`format: normalized`, `fiware-service: openiot`) para `AirQualityObserved`, `WeatherObserved` e `Alert`.
- Persistência no CrateDB no schema `mtopeniot`:

```sql
SELECT * FROM mtopeniot.etairqualityobserved ORDER BY time_index DESC LIMIT 5;
```

Via API HTTP:

```bash
curl -X POST http://localhost:4200/_sql \
  -H "Content-Type: application/json" \
  -d '{"stmt":"SELECT * FROM mtopeniot.etairqualityobserved ORDER BY time_index DESC LIMIT 5"}'
```

## Grafana

- **Data Source:** PostgreSQL (`crate:5432`, db `doc`, user `crate`, senha vazia, SSL `disable`).
- **Time range:** `Last 15 minutes` (ou `Last 5 minutes`) · **Refresh:** `5s`.
- **Séries temporais (`Time series`):**

```sql
SELECT time_index AS time, entity_id AS metric, pm25 AS value
FROM mtopeniot.etairqualityobserved
WHERE $__timeFilter(time_index)
ORDER BY time_index
```
*(Trocar `pm25` por `pm10` ou `no2` nos demais painéis.)*

- **Mapa (`Geomap`):**

```sql
SELECT id, time, latitude, longitude, value
FROM (
  SELECT
    entity_id AS id,
    time_index AS time,
    latitude(location_centroid) AS latitude,
    longitude(location_centroid) AS longitude,
    pm25 AS value,
    ROW_NUMBER() OVER (PARTITION BY entity_id ORDER BY time_index DESC) AS rn
  FROM mtopeniot.etairqualityobserved
  WHERE $__timeFilter(time_index)
    AND location_centroid IS NOT NULL
) t
WHERE rn = 1
```

- **Geomap:** `Location mode = Coords` (`latitude` / `longitude`), basemap `OpenStreetMap`, thresholds absolutos (`Base` verde, `15` amarelo, `25` vermelho).

## Módulo de IA

O `ai-service` consulta o histórico no CrateDB e aciona uma LLM compatível com `/chat/completions` (Groq/OpenAI) sob demanda.

| Endpoint (via gateway) | Função |
|---|---|
| `GET /ai/health` | Status do serviço e configuração do modelo |
| `GET /ai/history?limit=50` | Últimas leituras do CrateDB |
| `GET /ai/prompt` | Prompt `system` + `user` enviado à LLM |
| `POST /ai/analyze` | Executa análise e retorna JSON estruturado |

```bash
curl -X POST -H "Authorization: Bearer <TOKEN>" \
  http://localhost:1026/ai/analyze
```

- **Saída:** `risco`, `estacoes_criticas`, `justificativa_numerica`, `recomendacoes`, `limitacoes`, `engine` (`llm` ou `fallback-deterministico`), `model`.
- **Controle de alucinação:** envio apenas da última leitura real por estação, limites OMS explícitos (PM25 > 15, PM10 > 45, NO2 > 25) e restrição de resposta em JSON estrito.
- Ausência de `LLM_API_KEY` aciona fallback determinístico pelas mesmas regras.

## Variáveis de Ambiente (`.env.example`)

```env
JWT_SECRET=dev-secret-change-me
AUTH_USER=demo
AUTH_PASS=demo
TOKEN_EXPIRE_MINUTES=120

LLM_API_KEY=
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_MODEL=openai/gpt-oss-120b

INTERVAL=5
ITERATIONS=0
```

## Vídeo de Demonstração

https://youtu.be/oec_Tctj8LA

## Estrutura

```text
├── docker-compose.yml
├── .env.example
├── .gitignore
├── auth-gateway/
├── ai-service/
├── simulator/
├── models/
├── subscriptions/
└── README.md
```