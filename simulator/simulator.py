import datetime
import json
import math
import os
import random
import time

import requests

GATEWAY_URL = os.getenv("GATEWAY_URL", "http://auth-gateway:8000")
AUTH_USER = os.getenv("AUTH_USER", "demo")
AUTH_PASS = os.getenv("AUTH_PASS", "demo")
INTERVAL = float(os.getenv("INTERVAL", "5"))
ITERATIONS = int(os.getenv("ITERATIONS", "0"))

CONTEXT = ["https://uri.etsi.org/ngsi-ld/v1/ngsi-ld-core-context.jsonld"]

STATIONS = [
    {
        "id": "urn:ngsi-ld:PointOfInterest:Natal:Centro",
        "slug": "Centro",
        "name": "Centro",
        "coords": [-35.209, -5.795],
        "base_pm25": 22.0,
        "traffic": 0.55,
        "dust": 1.35,
    },
    {
        "id": "urn:ngsi-ld:PointOfInterest:Natal:PontaNegra",
        "slug": "PontaNegra",
        "name": "Ponta Negra",
        "coords": [-35.185, -5.890],
        "base_pm25": 12.0,
        "traffic": 0.35,
        "dust": 1.15,
    },
    {
        "id": "urn:ngsi-ld:PointOfInterest:Natal:Alecrim",
        "slug": "Alecrim",
        "name": "Alecrim",
        "coords": [-35.225, -5.805],
        "base_pm25": 38.0,
        "traffic": 0.65,
        "dust": 1.60,
    },
]


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def login() -> str:
    r = requests.post(
        f"{GATEWAY_URL}/auth/token",
        json={"username": AUTH_USER, "password": AUTH_PASS},
        timeout=10,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/ld+json",
        "Accept": "application/json",
    }


def upsert(token_holder: dict, entities: list, label: str):
    """Envia upsert; se o token expirar (401), refaz login e tenta de novo."""
    r = requests.post(
        f"{GATEWAY_URL}/ngsi-ld/v1/entityOperations/upsert",
        headers=headers(token_holder["token"]),
        data=json.dumps(entities),
        timeout=15,
    )
    if r.status_code == 401:
        print("[AUTH] Token expirado — renovando login...")
        token_holder["token"] = login()
        r = requests.post(
            f"{GATEWAY_URL}/ngsi-ld/v1/entityOperations/upsert",
            headers=headers(token_holder["token"]),
            data=json.dumps(entities),
            timeout=15,
        )

    if r.status_code in (200, 201, 204):
        print(f"[OK] upsert {label}: {r.status_code}")
    else:
        print(f"[ERRO] upsert {label}: {r.status_code} {r.text[:250]}")


def severity(pm25: float) -> str:
    if pm25 > 50:
        return "critico"
    if pm25 > 25:
        return "alto"
    if pm25 > 15:
        return "moderado"
    return "baixo"


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def main():
    print(f"[INIT] Gateway={GATEWAY_URL}  INTERVAL={INTERVAL}s  ITERATIONS={'∞' if ITERATIONS == 0 else ITERATIONS}")

    token_holder = {"token": login()}
    print("[AUTH] token JWT obtido com sucesso")

    # PointOfInterest
    pois = []
    for s in STATIONS:
        pois.append({
            "id": s["id"],
            "type": "PointOfInterest",
            "name": {"type": "Property", "value": f"Estação {s['name']}"},
            "description": {"type": "Property", "value": "Estação de monitoramento de qualidade do ar (simulada)"},
            "category": {"type": "Property", "value": ["AirQualityStation"]},
            "location": {"type": "GeoProperty", "value": {"type": "Point", "coordinates": s["coords"]}},
            "@context": CONTEXT,
        })
    upsert(token_holder, pois, "PointOfInterest (x3)")

    # Estado inicial (random walk) por estação
    state = {}
    for s in STATIONS:
        state[s["slug"]] = {
            "pm25": s["base_pm25"],
            "pm10_extra": 0.0,
            "no2_extra": 0.0,
        }

    i = 0
    while ITERATIONS == 0 or i < ITERATIONS:
        ts = now_iso()

        # Ciclo rápido de "rush hour" para a demo: 1 pico a cada ~2 min (24 iterações de 5s)
        cycle = math.sin((i % 24) / 24.0 * 2 * math.pi)
        rush = 1.0 + 0.35 * cycle

        batch = []
        for s in STATIONS:
            st = state[s["slug"]]

            wind = clamp(3.5 + 0.5 * math.sin(i / 10.0) + random.uniform(-0.8, 0.8), 0.5, 8.0)
            rain = 0.0 if random.random() > 0.15 else random.uniform(0.2, 3.0)
            temp = 28.0 + 1.5 * math.sin(i / 30.0) + random.uniform(-0.4, 0.4)
            hum = clamp(65.0 - 0.5 * (temp - 28.0) + random.uniform(-2, 2), 40, 95)

            dispersion = 1.0 / (1.0 + 0.12 * wind + 0.15 * rain)
            target = s["base_pm25"] * rush * dispersion
            st["pm25"] = clamp(0.85 * st["pm25"] + 0.15 * target + random.uniform(-1.2, 1.2), 2.0, 80.0)
            pm25 = st["pm25"]

            st["pm10_extra"] = clamp(0.9 * st["pm10_extra"] + random.uniform(-1.5, 2.0), -8.0, 25.0)
            pm10 = clamp(pm25 * s["dust"] + 6.0 + st["pm10_extra"], 4.0, 140.0)

            traffic_wave = 1.0 + 0.5 * math.sin((i % 24) / 24.0 * 2 * math.pi + 0.8)
            st["no2_extra"] = clamp(0.9 * st["no2_extra"] + random.uniform(-1.0, 1.5), -5.0, 15.0)
            no2 = clamp(pm25 * s["traffic"] * traffic_wave + 3.0 + st["no2_extra"], 1.0, 60.0)

            observed_id = f"urn:ngsi-ld:AirQualityObserved:Natal:{s['slug']}"
            weather_id = f"urn:ngsi-ld:WeatherObserved:Natal:{s['slug']}"
            alert_id = f"urn:ngsi-ld:Alert:Natal:{s['slug']}"

            batch.append({
                "id": observed_id,
                "type": "AirQualityObserved",
                "dateObserved": {"type": "Property", "value": {"@type": "DateTime", "@value": ts}},
                "PM25": {"type": "Property", "value": round(pm25, 2), "unitCode": "GQ"},
                "PM10": {"type": "Property", "value": round(pm10, 2), "unitCode": "GQ"},
                "NO2": {"type": "Property", "value": round(no2, 2), "unitCode": "GP"},
                "temperature": {"type": "Property", "value": round(temp, 2)},
                "relativeHumidity": {"type": "Property", "value": round(hum, 2)},
                "location": {"type": "GeoProperty", "value": {"type": "Point", "coordinates": s["coords"]}},
                "refPointOfInterest": {"type": "Relationship", "object": s["id"]},
                "@context": CONTEXT,
            })

            batch.append({
                "id": weather_id,
                "type": "WeatherObserved",
                "dateObserved": {"type": "Property", "value": {"@type": "DateTime", "@value": ts}},
                "temperature": {"type": "Property", "value": round(temp, 2), "unitCode": "CEL"},
                "relativeHumidity": {"type": "Property", "value": round(hum, 2), "unitCode": "P1"},
                "windSpeed": {"type": "Property", "value": round(wind, 2), "unitCode": "MTS"},
                "precipitation": {"type": "Property", "value": round(rain, 2), "unitCode": "MMT"},
                "location": {"type": "GeoProperty", "value": {"type": "Point", "coordinates": s["coords"]}},
                "refPointOfInterest": {"type": "Relationship", "object": s["id"]},
                "@context": CONTEXT,
            })

            batch.append({
                "id": alert_id,
                "type": "Alert",
                "category": {"type": "Property", "value": ["airQuality"]},
                "severity": {"type": "Property", "value": severity(pm25)},
                "description": {
                    "type": "Property",
                    "value": f"Estação {s['name']}: PM25={pm25:.1f} µg/m³, PM10={pm10:.1f}, NO2={no2:.1f}",
                },
                "dateIssued": {"type": "Property", "value": {"@type": "DateTime", "@value": ts}},
                "location": {"type": "GeoProperty", "value": {"type": "Point", "coordinates": s["coords"]}},
                "refPointOfInterest": {"type": "Relationship", "object": s["id"]},
                "refObserved": {"type": "Relationship", "object": observed_id},
                "@context": CONTEXT,
            })

        upsert(token_holder, batch, f"rodada {i+1}")
        i += 1
        if ITERATIONS == 0 or i < ITERATIONS:
            time.sleep(INTERVAL)


if __name__ == "__main__":
    main()