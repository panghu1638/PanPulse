import configparser

# tomllib 是 3.11+ stdlib：CI（3.12）全量执行本契约；本地系统 python3.9
# 优雅跳过而非收集报错（2026-10-17，跳过会在报告显示 skipped 非绿砃）
import pytest

pytest.importorskip("tomllib")
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yml"
RUFF_CONFIG_PATH = ROOT / "ruff.toml"
DEV_REQUIREMENTS_PATH = ROOT / "backend" / "requirements-dev.txt"
PYTEST_CONFIG_PATH = ROOT / "pytest.ini"


def workflow_text():
    return WORKFLOW_PATH.read_text(encoding="utf-8")


def workflow_lines():
    return set(workflow_text().splitlines())


def job_lines(lines, job_name):
    prefix = f"  {job_name}:"
    start = lines.index(prefix) + 1
    end = next(
        (
            index
            for index in range(start, len(lines))
            if lines[index].startswith("  ")
            and not lines[index].startswith("    ")
            and lines[index].rstrip().endswith(":")
        ),
        len(lines),
    )
    return lines[start:end]


def test_ci_triggers_permissions_and_stale_run_cancellation():
    lines = workflow_lines()

    required = {
        "on:",
        "  push:",
        "    branches: [main]",
        "  pull_request:",
        "    branches: [main]",
        "permissions:",
        "  contents: read",
        "concurrency:",
        "  group: ci-${{ github.ref }}",
        "  cancel-in-progress: true",
    }
    assert required <= lines


def test_backend_job_uses_python_312_ruff_and_pytest():
    job = job_lines(workflow_text().splitlines(), "backend")

    assert "    runs-on: ubuntu-latest" in job
    assert "        uses: actions/checkout@v4" in job
    assert "        uses: actions/setup-python@v5" in job
    assert "          python-version: '3.12'" in job
    assert "          cache: pip" in job
    assert "          cache-dependency-path: backend/requirements*.txt" in job
    assert "        run: python -m pip install --requirement backend/requirements-dev.txt" in job
    assert "        run: ruff check ." in job
    assert "TUSHARE_TOKEN" not in "\n".join(job)
    assert '        run: pytest -m "not external_data"' in job


def test_frontend_job_uses_node_22_npm_cache_and_required_checks():
    job = job_lines(workflow_text().splitlines(), "frontend")

    assert "    runs-on: ubuntu-latest" in job
    assert "        working-directory: frontend" in job
    assert "        uses: actions/checkout@v4" in job
    assert "        uses: actions/setup-node@v4" in job
    assert "          node-version: '22'" in job
    assert "          cache: npm" in job
    assert "          cache-dependency-path: frontend/package-lock.json" in job

    commands = [line.removeprefix("        run: ") for line in job if line.startswith("        run: ")]
    assert commands == [
        "npm ci",
        "npx tsc --noEmit",
        "npm run lint",
        "npm test",
        "npm run build",
    ]


def test_ci_has_no_secrets_or_local_service_dependencies():
    text = workflow_text().lower()

    assert "secrets." not in text
    assert "services:" not in text
    assert "reviews.db" not in text
    assert ".env" not in text
    assert "localhost" not in text
    assert "127.0.0.1" not in text


def test_ruff_baseline_is_scoped_to_backend_and_tests_only():
    config = tomllib.loads(RUFF_CONFIG_PATH.read_text(encoding="utf-8"))

    assert config["target-version"] == "py312"
    assert config["include"] == ["backend/**/*.py", "tests/**/*.py"]
    assert config["lint"]["select"] == ["E9", "F821"]


def test_external_data_tests_are_registered_and_excluded_in_ci():
    parser = configparser.ConfigParser()
    parser.read(PYTEST_CONFIG_PATH, encoding="utf-8")
    markers = parser["pytest"]["markers"].splitlines()
    marker_descriptions = {
        line.split(":", 1)[0].strip(): line.split(":", 1)[1].strip()
        for line in markers
        if ":" in line
    }

    assert marker_descriptions["external_data"] == "requires live external market data"


def test_backend_dev_tool_dependencies_are_pinned():
    lines = {
        line.strip()
        for line in DEV_REQUIREMENTS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert "ruff==0.17.0" in lines
    assert "httpx==0.28.1" in lines
