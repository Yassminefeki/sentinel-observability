#!/usr/bin/env python3
"""Generate the least-privilege credentials and the app node's credentials file.

Runs on Nour's PC with the system Python (standard library only). Values are never printed.

  python3 scripts/credentials.py status                  # which variables are set (names only)
  python3 scripts/credentials.py generate                # fill every empty access-control
                                                         #   variable in .env (backup first)
  python3 scripts/credentials.py app-file                # write sentinel-app-credentials.env
                                                         #   for Yesmine, then send it once over
                                                         #   Tailscale (docs/security.md, step 3)

Existing values are never changed (no silent rotation). Usernames get the suggested names
from docs/security.md; passwords are 32 random URL-safe characters (safe in connection URIs).
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

USERNAMES = {
    "MONGO_INGEST_USERNAME": "sentinel_ingest",
    "MONGO_APP_USERNAME": "sentinel_app",
    "MONGO_READONLY_USERNAME": "sentinel_readonly",
    "REDIS_INGEST_USERNAME": "sentinel_ingest",
    "REDIS_APP_USERNAME": "sentinel_app",
    "ES_INGEST_USERNAME": "sentinel_ingest",
    "ES_APP_USERNAME": "sentinel_app",
}
PASSWORDS = [
    "MONGO_INGEST_PASSWORD",
    "MONGO_APP_PASSWORD",
    "MONGO_READONLY_PASSWORD",
    "REDIS_INGEST_PASSWORD",
    "REDIS_APP_PASSWORD",
    "ELASTIC_PASSWORD",
    "KIBANA_SYSTEM_PASSWORD",
    "ES_INGEST_PASSWORD",
    "ES_APP_PASSWORD",
]
FLAGS = {"ES_SECURITY_ENABLED": "true"}
SECTION = "# --- Access control (docs/security.md) ---------------------------------------"


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines (last one wins); inline ' #' comments and quotes removed."""
    env: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")
        env[key.strip()] = value
    return env


def fill(text: str, password=lambda: secrets.token_urlsafe(24)) -> tuple[str, list[str]]:
    """Return (new .env text, names filled). Only empty or missing variables are set."""
    wanted = dict(USERNAMES) | {k: None for k in PASSWORDS} | dict(FLAGS)
    current = parse_env(text)
    values = {}
    for key, default in wanted.items():
        if current.get(key, "") != "" and not (key in FLAGS and current[key] != FLAGS[key]):
            continue
        values[key] = default if default is not None else password()
    if not values:
        return text, []
    lines, done = text.splitlines(), set()
    for i, line in enumerate(lines):
        key = (
            line.split("=", 1)[0].strip()
            if "=" in line and not line.lstrip().startswith("#")
            else ""
        )
        if key in values and key not in done:
            lines[i] = f"{key}={values[key]}"
            done.add(key)
    missing = [k for k in values if k not in done]
    if missing:
        lines += ["", SECTION] + [f"{k}={values[k]}" for k in missing]
    return "\n".join(lines) + "\n", list(values)


def app_block(env: dict[str, str]) -> str:
    """Variables the app node (Yesmine's .env) needs once security is on."""
    ip = env.get("NOUR_TS_IP") or "<NOUR_TS_IP>"
    need = [
        "MONGO_APP_USERNAME",
        "MONGO_APP_PASSWORD",
        "MONGO_READONLY_USERNAME",
        "MONGO_READONLY_PASSWORD",
        "REDIS_APP_USERNAME",
        "REDIS_APP_PASSWORD",
        "ES_APP_USERNAME",
        "ES_APP_PASSWORD",
        "NEO4J_PASSWORD",
    ]
    absent = [k for k in need if not env.get(k)]
    if absent:
        raise SystemExit(f"missing in .env: {', '.join(absent)} (run `generate` first)")
    e = env
    return "\n".join(
        [
            "# Sentinel app node credentials. Merge into your .env, then DELETE this file.",
            "# Replaces MONGODB_URI, REDIS_URL, ELASTICSEARCH_* and NEO4J_* in your .env.",
            f"MONGODB_URI=mongodb://{e['MONGO_APP_USERNAME']}:{e['MONGO_APP_PASSWORD']}"
            f"@{ip}:27017/?authSource=admin",
            f"MONGODB_READONLY_URI=mongodb://{e['MONGO_READONLY_USERNAME']}:"
            f"{e['MONGO_READONLY_PASSWORD']}@{ip}:27017/?authSource=admin",
            f"REDIS_URL=redis://{e['REDIS_APP_USERNAME']}:{e['REDIS_APP_PASSWORD']}@{ip}:6379/0",
            f"ELASTICSEARCH_URL=http://{ip}:9200",
            f"ELASTICSEARCH_USERNAME={e['ES_APP_USERNAME']}",
            f"ELASTICSEARCH_PASSWORD={e['ES_APP_PASSWORD']}",
            f"NEO4J_URI=bolt://{ip}:7687",
            "NEO4J_USER=neo4j",
            f"NEO4J_PASSWORD={e['NEO4J_PASSWORD']}",
            "",
        ]
    )


def _write_private(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 600


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("command", choices=["status", "generate", "app-file"])
    ap.add_argument("--env", default=str(ROOT / ".env"))
    ap.add_argument("--out", default="sentinel-app-credentials.env")
    a = ap.parse_args(argv)
    env_path = Path(a.env)
    if not env_path.is_file():
        print(f"{env_path} not found", file=sys.stderr)
        return 1
    text = env_path.read_text(encoding="utf-8")
    env = parse_env(text)

    if a.command == "status":
        for key in [*USERNAMES, *PASSWORDS, *FLAGS]:
            state = "set" if env.get(key) else "EMPTY"
            if key in FLAGS:
                state = env.get(key) or "unset"
            print(f"  {key:<26} {state}")
        return 0

    if a.command == "generate":
        new_text, filled = fill(text)
        if not filled:
            print("nothing to do: every access-control variable is already set")
            return 0
        backup = env_path.with_name(env_path.name + ".before-security")
        if not backup.exists():
            shutil.copy2(env_path, backup)
            os.chmod(backup, stat.S_IRUSR | stat.S_IWUSR)
            print(f"backup: {backup.name}")
        _write_private(env_path, new_text)
        print(f"filled {len(filled)} variable(s): {', '.join(filled)}")
        return 0

    out = Path(a.out)
    _write_private(out, app_block(env))
    print(f"wrote {out} (mode 600). Send it once over Tailscale, then delete it:")
    print(f"  nc -l -N {env.get('NOUR_TS_IP', '<NOUR_TS_IP>')} 8090 < {out}   # waits for Yesmine")
    print(f"  shred -u {out}                                  # after she confirms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
