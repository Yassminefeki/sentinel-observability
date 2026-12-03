"""Shell scripts: syntax of every script, and the readiness logic of scripts/data-node.sh."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = sorted(
    [
        *ROOT.glob("scripts/*.sh"),
        ROOT / "infra/redis/start.sh",
        ROOT / "benchmarks/run_benchmarks.sh",
    ]
)
ALL_READY = """kafka running healthy
mongodb running healthy
redis running healthy
neo4j running healthy
elasticsearch running healthy
metrics-consumer running
traces-consumer running
logs-consumer running
kafka-init exited
kibana exited
"""


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_shell_syntax(script):
    subprocess.run(["bash", "-n", str(script)], check=True)


def not_ready(lines: str) -> tuple[int, list[str]]:
    r = subprocess.run(
        ["bash", str(ROOT / "scripts/data-node.sh"), "_not_ready"],
        input=lines,
        capture_output=True,
        text=True,
    )
    return r.returncode, r.stdout.split("\n")[:-1]


def test_all_core_services_ready():
    assert not_ready(ALL_READY) == (0, [])


def test_unhealthy_restarting_and_missing_services_are_reported():
    lines = ALL_READY.replace("neo4j running healthy", "neo4j running starting")
    lines = lines.replace("traces-consumer running", "traces-consumer restarting")
    lines = "\n".join(line for line in lines.splitlines() if not line.startswith("logs-consumer"))
    code, pending = not_ready(lines)
    assert code == 1
    assert pending == [
        "neo4j (starting)",
        "traces-consumer (restarting)",
        "logs-consumer (missing)",
    ]


def test_usage_without_command():
    r = subprocess.run(["bash", str(ROOT / "scripts/data-node.sh")], capture_output=True, text=True)
    assert r.returncode == 2 and "data-node.sh up" in r.stdout
