# FIWARE — Monitoramento de Qualidade do Ar Urbano

MVP de monitoramento da qualidade do ar urbano com GEs do FIWARE.

## Arquitetura

Sensor (simulado) → IoT Agent JSON → Orion-LD → QuantumLeap → CrateDB → Grafana

## Pré-requisitos

- Docker Desktop instalado e em execução
- WSL 2 configurado (Windows)

## Como subir

docker compose up -d

Aguardar 30 segundos, pois tive bastante problema por não esperar.

## Verificar containers

docker compose ps

## Serviços e portas

| Serviço | URL |
|---|---|
| Orion-LD | http://localhost:1026/version |
| QuantumLeap | http://localhost:8668/health |
| CrateDB | http://localhost:4200 |
| Grafana | http://localhost:3000 |
| IoT Agent | http://localhost:4041/iot/about |

## Como parar

docker compose down

Não usar `docker compose down -v` (apaga os dados).

## Hello World

### 1. Criar entidade no Orion-LD

curl -X POST http://localhost:1026/ngsi-ld/v1/entities \
  -H "Content-Type: application/ld+json" \
  -d '{
    "id": "urn:ngsi-ld:AirQualityObserved:Natal:Station001",
    "type": "AirQualityObserved",
    "NO2": { "type": "Property", "value": 22 },
    "PM25": { "type": "Property", "value": 12.5 },
    "temperature": { "type": "Property", "value": 28 },
    "relativeHumidity": { "type": "Property", "value": 65 },
    "@context": ["https://uri.etsi.org/ngsi-ld/v1/ngsi-ld-core-context.jsonld"]
  }'

### 2. Criar subscription para o QuantumLeap

curl -X POST http://localhost:1026/ngsi-ld/v1/subscriptions \
  -H "Content-Type: application/ld+json" \
  -d '{
    "description": "Notificacao para o QuantumLeap",
    "type": "Subscription",
    "entities": [{ "type": "AirQualityObserved" }],
    "notification": {
      "format": "normalized",
      "endpoint": {
        "uri": "http://quantumleap:8668/v2/notify",
        "accept": "application/json",
        "receiverInfo": [
          { "key": "fiware-service", "value": "openiot" }
        ]
      }
    },
    "@context": ["https://uri.etsi.org/ngsi-ld/v1/ngsi-ld-core-context.jsonld"]
  }'

### 3. Atualizar entidade

curl -X PATCH http://localhost:1026/ngsi-ld/v1/entities/urn:ngsi-ld:AirQualityObserved:Natal:Station001/attrs \
  -H "Content-Type: application/ld+json" \
  -d '{
    "NO2": { "type": "Property", "value": 30 },
    "@context": ["https://uri.etsi.org/ngsi-ld/v1/ngsi-ld-core-context.jsonld"]
  }'

### 4. Verificar no CrateDB

http://localhost:4200 → SELECT * FROM mtopeniot.etairqualityobserved;

### 5. Grafana

http://localhost:3000 → datasource PostgreSQL (host crate:5432, db doc, user crate, SSL disable, versão 10)

## Data Model

AirQualityObserved — https://github.com/FIWARE/data-models/tree/master/specs/Environment/AirQualityObserved

Observação: PM2.5 adaptado para PM25 por limitação do CrateDB.