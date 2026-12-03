"""Read and switch the OpenTelemetry Demo's feature flags (flagd file provider).

flagd watches its JSON file and reloads it on every write, so setting a flag's
`defaultVariant` to "off" here disables the fault within a second.
"""

from __future__ import annotations

import json
from pathlib import Path

OFF = "off"

# Fault flags that act on (or show up as errors/latency in) each service.
SERVICE_FLAGS: dict[str, tuple[str, ...]] = {
    "ad": ("adFailure", "adHighCpu", "adManualGc"),
    "cart": ("cartFailure", "failedReadinessProbe", "valkeyMemoryPressure"),
    "checkout": ("paymentFailure", "paymentUnreachable", "kafkaQueueProblems", "cartFailure"),
    "email": ("emailMemoryLeak",),
    "fraud-detection": ("kafkaConsumerDead", "kafkaQueueProblems"),
    "frontend": ("productCatalogFailure", "imageSlowLoad", "loadGeneratorFloodHomepage"),
    "frontend-proxy": ("imageSlowLoad", "loadGeneratorFloodHomepage"),
    "image-provider": ("imageSlowLoad",),
    "payment": ("paymentFailure", "paymentUnreachable"),
    "product-catalog": ("productCatalogFailure", "productCatalogLockContention"),
    "recommendation": ("recommendationCacheFailure",),
    "shipping": ("intlShippingSlowdown",),
    "quote": ("intlShippingSlowdown",),
}


class FlagStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def available(self) -> bool:
        return self.path.is_file()

    def _load(self) -> dict:
        return json.loads(self.path.read_text())

    def active(self) -> dict[str, str]:
        """Flags whose default variant is not "off": {flag: variant}."""
        flags = self._load().get("flags", {})
        return {
            name: f.get("defaultVariant")
            for name, f in flags.items()
            if f.get("state") == "ENABLED" and f.get("defaultVariant") != OFF
            and OFF in f.get("variants", {})
        }

    def active_for(self, service: str) -> dict[str, str]:
        related = SERVICE_FLAGS.get(service, ())
        return {k: v for k, v in self.active().items() if k in related}

    def enable(self, name: str, variant: str) -> str:
        """Set `name`'s default variant to `variant`; return the previous variant."""
        data = self._load()
        flag = data.get("flags", {}).get(name)
        if flag is None or variant not in flag.get("variants", {}):
            raise KeyError(f"unknown flag or variant: {name}={variant}")
        previous = flag.get("defaultVariant")
        if previous != variant:
            flag["defaultVariant"] = variant
            self.path.write_text(json.dumps(data, indent=2) + "\n")
        return previous

    def disable(self, names: list[str]) -> dict[str, str]:
        """Set each flag's default variant to "off"; return {flag: previous variant}.

        Written in place (not replace-by-rename) because flagd watches this exact file.
        """
        data = self._load()
        previous: dict[str, str] = {}
        for name in names:
            flag = data.get("flags", {}).get(name)
            if flag is None or OFF not in flag.get("variants", {}):
                raise KeyError(f"unknown flag or no 'off' variant: {name}")
            if flag.get("defaultVariant") != OFF:
                previous[name] = flag["defaultVariant"]
                flag["defaultVariant"] = OFF
        if previous:
            self.path.write_text(json.dumps(data, indent=2) + "\n")
        return previous
