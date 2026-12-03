"""Shared Kafka consume loop used by the three consumers."""

from __future__ import annotations

import json
import logging
import signal
from collections.abc import Callable
from typing import Any

from confluent_kafka import Consumer, KafkaError

from common.config import Settings

Handler = Callable[[dict[str, Any]], None]


def run_consumer(settings: Settings, topic: str, group_id: str, handler: Handler,
                 logger: logging.Logger) -> None:
    """Consume `topic`, decode each OTLP/JSON message and pass it to `handler`."""
    consumer = Consumer(
        {
            "bootstrap.servers": settings.kafka_bootstrap_servers,
            "group.id": group_id,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": True,
        }
    )
    consumer.subscribe([topic])
    logger.info("subscribed to %s on %s (group %s)", topic,
                settings.kafka_bootstrap_servers, group_id)

    running = True

    def _stop(*_: object) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    try:
        while running:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                if msg.error().code() != KafkaError._PARTITION_EOF:
                    logger.error("kafka error: %s", msg.error())
                continue
            try:
                payload = json.loads(msg.value())
            except (json.JSONDecodeError, TypeError) as exc:
                logger.warning("skipping non-JSON message at offset %s: %s", msg.offset(), exc)
                continue
            try:
                handler(payload)
            except Exception:  # keep consuming; a bad message must not kill the consumer
                logger.exception("handler failed at offset %s", msg.offset())
    finally:
        consumer.close()
        logger.info("consumer closed")
