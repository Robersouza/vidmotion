from __future__ import annotations

from pathlib import Path

from httpx import AsyncClient
import yaml

from app.config import Settings
from app.redis_client import build_arq_redis_settings


async def test_health_ok_and_security_headers(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "status": "ok",
        "checks": {"postgres": "ok", "redis": "ok"},
    }
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "x-request-id" in response.headers


async def test_health_degraded_when_redis_fails(
    client: AsyncClient,
    app_env: dict,
) -> None:
    class BrokenRedis:
        async def ping(self) -> bool:
            raise ConnectionError("redis unreachable")

    original = app_env["app"].state.redis
    app_env["app"].state.redis = BrokenRedis()
    try:
        response = await client.get("/health")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "degraded"
        assert body["checks"]["postgres"] == "ok"
        assert body["checks"]["redis"] == "error"
    finally:
        app_env["app"].state.redis = original


def test_settings_builds_safe_urls_for_special_coolify_passwords() -> None:
    settings = Settings(
        database_url="",
        postgres_user="vidmotion",
        postgres_password="p@ss:w/ord#123%+",
        postgres_host="postgres",
        postgres_port=5432,
        postgres_db="vidmotion",
        redis_url="",
        redis_host="redis",
        redis_port=6379,
        redis_db=0,
        redis_password="r@dis:p/ass#456",
    )
    assert "p%40ss%3Aw%2Ford%23123%25%2B" in settings.database_url
    assert settings.database_url.startswith("postgresql+asyncpg://vidmotion:")

    arq_settings = build_arq_redis_settings(settings)
    assert arq_settings.host == "redis"
    assert arq_settings.port == 6379
    assert arq_settings.password == "r@dis:p/ass#456"


def test_docker_compose_coolify_topology_and_memory_limits() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    for filename in ("docker-compose.yml", "docker-compose.ghcr.yml"):
        compose = yaml.safe_load(
            (repo_root / filename).read_text(encoding="utf-8")
        )
        services = compose["services"]

        # Coolify controls stack project naming; no hardcoded top-level `name`.
        assert "name" not in compose

        assert {"web", "api", "worker", "postgres", "redis"}.issubset(set(services.keys()))

        assert set(services["web"]["networks"]) == {"frontend"}
        assert set(services["api"]["networks"]) == {"frontend", "backend"}
        assert set(services["worker"]["networks"]) == {"backend"}
        assert set(services["postgres"]["networks"]) == {"backend"}
        assert set(services["redis"]["networks"]) == {"backend"}

        # Production compose uses Coolify Traefik expose + SERVICE_FQDN_* (no host ports).
        for svc_name, svc_def in services.items():
            assert "ports" not in svc_def, f"{filename}: unexpected host ports on {svc_name}"

        assert "SERVICE_FQDN_WEB_3000" in services["web"]["environment"]
        assert "SERVICE_FQDN_API_8000" in services["api"]["environment"]
        assert "SERVICE_FQDN_WORKER" not in services["worker"]["environment"]

        # Exact memory limits required by infra specification.
        assert services["api"]["deploy"]["resources"]["limits"]["memory"] == "512M"
        assert services["worker"]["deploy"]["resources"]["limits"]["memory"] == "512M"
        assert services["postgres"]["deploy"]["resources"]["limits"]["memory"] == "1G"
        assert services["redis"]["deploy"]["resources"]["limits"]["memory"] == "512M"

        # Redis maxmemory and eviction policy.
        redis_cmd = " ".join(services["redis"]["command"])
        assert "--maxmemory 512mb" in redis_cmd
        assert "--maxmemory-policy allkeys-lru" in redis_cmd

        # Worker entrypoint command.
        assert services["worker"]["command"] == ["arq", "app.worker.WorkerSettings"]

        # Every service defines a healthcheck.
        for svc_name, svc_def in services.items():
            assert "healthcheck" in svc_def, f"{filename}: missing healthcheck on {svc_name}"

    # Verify local override binds only web and api to localhost.
    override = yaml.safe_load(
        (repo_root / "docker-compose.override.yml").read_text(encoding="utf-8")
    )
    assert set(override["services"].keys()) == {"api", "web"}
