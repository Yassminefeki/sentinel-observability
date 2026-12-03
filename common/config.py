"""Shared configuration: every setting is read from environment variables."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    kafka_bootstrap_servers: str
    mongodb_uri: str
    redis_url: str
    neo4j_uri: str
    neo4j_user: str
    neo4j_password: str
    elasticsearch_url: str
    llm_api_key: str
    llm_model: str
    llm_base_url: str
    demo_flagd_file: str = "/flagd/demo.flagd.json"
    operator_password: str = ""
    auto_rollback: bool = False

    # Kafka topics (fixed data contract, see docs/telemetry-formats.md)
    topic_metrics: str = "otel.metrics"
    topic_traces: str = "otel.traces"
    topic_logs: str = "otel.logs"

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            kafka_bootstrap_servers=_env("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"),
            mongodb_uri=_env("MONGODB_URI", "mongodb://localhost:27017"),
            redis_url=_env("REDIS_URL", "redis://localhost:6379/0"),
            neo4j_uri=_env("NEO4J_URI", "bolt://localhost:7687"),
            neo4j_user=_env("NEO4J_USER", "neo4j"),
            neo4j_password=_env("NEO4J_PASSWORD"),
            elasticsearch_url=_env("ELASTICSEARCH_URL", "http://localhost:9200"),
            llm_api_key=_env("LLM_API_KEY"),
            llm_model=_env("LLM_MODEL"),
            llm_base_url=_env("LLM_BASE_URL"),
            demo_flagd_file=_env("DEMO_FLAGD_FILE", "/flagd/demo.flagd.json"),
            operator_password=_env("OPERATOR_PASSWORD"),
            auto_rollback=_env("AUTO_ROLLBACK", "false").strip().lower() in ("1", "true", "yes"),
        )


def get_settings() -> Settings:
    return Settings.from_env()


def setup_logging(name: str) -> logging.Logger:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return logging.getLogger(name)
