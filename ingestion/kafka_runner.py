"""Shared Kafka consume loop for the three consumers.

At-least-once: offsets are committed only after the handler has written the batch.
A handler exception stops the process (non-zero exit); Docker restarts it
(restart: unless-stopped) and it resumes from the last committed offset.
Messages that are not valid JSON are logged and skipped.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time
from collections.abc import Callable

from confluent_kafka import Consumer, KafkaError, KafkaException

from common.config import get_settings
from ingestion.otlp import decode

log = logging.getLogger("sentinel.ingestion")


def setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )


def make_consumer(group_id: str, topic: str) -> Consumer:
    consumer = Consumer(
        {
            "bootstrap.servers": get_settings().kafka_bootstrap_servers,
            "group.id": group_id,
            "enable.auto.commit": False,
            "auto.offset.reset": os.environ.get("KAFKA_AUTO_OFFSET_RESET", "latest"),
            "max.poll.interval.ms": 300_000,
            "session.timeout.ms": 45_000,
            "fetch.max.bytes": 16 * 1024 * 1024,
        }
    )
    consumer.subscribe([topic])
    return consumer


def commit(consumer: Consumer) -> None:
    try:
        consumer.commit(asynchronous=False)
    except KafkaException as e:
        if e.args and getattr(e.args[0], "code", lambda: None)() == KafkaError._NO_OFFSET:
            return  # nothing new to commit
        raise


def run(
    name: str,
    topic: str,
    group_id: str,
    handle: Callable[[list[dict]], None],
    tick: Callable[[bool], dict] | None = None,
    tick_every_s: float = 5.0,
    heartbeat: Callable[[str, dict], None] | None = None,
    batch_size: int = 500,
) -> None:
    """Consume `topic` forever.

    handle(payloads)  writes one batch of decoded OTLP requests.
    tick(force)       periodic work (flush windows, graph...); returns stats for the heartbeat.
                      Called with force=True once on shutdown.
    """
    setup_logging()
    consumer = make_consumer(group_id, topic)
    stopping = False

    def _stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    stats = {"messages": 0, "bad_messages": 0, "batches": 0, "started": time.time()}
    last_tick = last_log = time.time()
    extra: dict = {}
    log.info("%s consuming %s as group %s", name, topic, group_id)
    try:
        while not stopping:
            msgs = consumer.consume(num_messages=batch_size, timeout=1.0)
            payloads = []
            for m in msgs:
                err = m.error()
                if err is not None:
                    if err.code() == KafkaError._PARTITION_EOF:
                        continue
                    if err.fatal():
                        raise KafkaException(err)
                    log.warning("kafka error: %s", err)
                    continue
                p = decode(m.value())
                if p is None:
                    stats["bad_messages"] += 1
                    log.warning(
                        "skipping non-JSON message at %s[%s]@%s",
                        m.topic(),
                        m.partition(),
                        m.offset(),
                    )
                    continue
                payloads.append(p)
            if payloads:
                handle(payloads)
                stats["messages"] += len(payloads)
                stats["batches"] += 1
            if msgs:
                commit(consumer)

            now = time.time()
            if tick is not None and now - last_tick >= tick_every_s:
                extra = tick(False) or {}
                last_tick = now
            if now - last_log >= 60:
                snapshot = {**stats, **extra, "uptime_s": int(now - stats["started"])}
                log.info("%s stats %s", name, snapshot)
                if heartbeat is not None:
                    try:
                        heartbeat(name, {**snapshot, "time": now})
                    except Exception as e:  # heartbeat must never stop ingestion
                        log.warning("heartbeat failed: %s", e)
                last_log = now
    finally:
        try:
            if tick is not None:
                tick(True)
            commit(consumer)
        except Exception as e:  # noqa: BLE001
            log.error("final flush failed: %s", e)
        consumer.close()
        log.info("%s stopped", name)
