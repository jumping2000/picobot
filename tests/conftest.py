import os, sys, tempfile
from pathlib import Path
import pytest
sys.path.insert(0, os.path.dirname(__file__))
import fake_llm
import picobot.config

_tmp = tempfile.mkdtemp()
_TEST_ENV = dict(
    OPENROUTER_API_KEY="fake",
    OPENROUTER_BASE_URL="http://127.0.0.1:8765/v1",
    DATA_DIR=f"{_tmp}/data",
    WORKSPACE_DIR=f"{_tmp}/ws",
    MCP_CONFIG_PATH=f"{_tmp}/none.json",
    API_TOKENS="tok-a:alice,tok-b:bob",
    TELEGRAM_ALLOWED_USER_IDS="1,2",
)
for _f in picobot.config.Settings.model_fields:   # pulisce eventuali variabili PicoBot esportate nella shell
    os.environ.pop(_f.upper(), None)
    os.environ.pop(_f, None)
os.environ.update(_TEST_ENV)
picobot.config.CONFIG_FILE = Path(_tmp) / "none.yaml"   # un config/config.yaml locale non cambia la suite
fake_llm.start()


@pytest.fixture(scope="session", autouse=True)
def isolate_local_dotenv():
    """Esegue i test con cwd in _tmp (senza .env): il .env locale non altera i default ne' finisce nei traceback."""
    orig = os.getcwd()
    os.chdir(_tmp)
    try:
        yield
    finally:
        os.chdir(orig)


@pytest.fixture(autouse=True)
def clear_log():
    fake_llm.LOG.clear()
    yield
