import importlib.util
from pathlib import Path
import tomllib

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "integrations" / "codex" / "install_config.py"
SPEC = importlib.util.spec_from_file_location("codex_install_config", MODULE_PATH)
install_config = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install_config)


def test_registration_preserves_existing_config_and_is_repeatable(tmp_path):
    project = tmp_path / "空格 目录"
    local = project / ".codex"
    local.mkdir(parents=True)
    original = b'# keep this comment\r\nmodel = "example"\r\n'
    target = local / "config.toml"
    target.write_bytes(original)
    python = project / ".venv" / "Scripts" / "python.exe"
    assert not install_config.configure(project, python, check=True)
    assert target.read_bytes() == original

    assert install_config.configure(project, python)
    installed = target.read_bytes()
    assert original in installed
    parsed = tomllib.loads(installed.decode("utf-8"))
    assert parsed["mcp_optional_startup_grace_ms"] == 5000
    assert parsed["mcp_servers"]["memweave"]["command"] == str(python)
    assert set(parsed["hooks"]) == {"SessionStart", "UserPromptSubmit", "Stop"}
    assert install_config.configure(project, python, check=True)
    assert install_config.configure(project, python)
    assert target.read_bytes() == installed


def test_registration_respects_existing_startup_wait(tmp_path):
    original = 'mcp_optional_startup_grace_ms = 1200\n[mcp_servers.other]\ncommand = "other"\n'
    managed = install_config.managed_config(tmp_path, Path("python.exe"))
    parsed = tomllib.loads(install_config.update_config(original, managed))
    assert parsed["mcp_optional_startup_grace_ms"] == 1200
    assert parsed["mcp_servers"]["other"]["command"] == "other"


def test_registration_refuses_to_replace_another_memweave_server(tmp_path):
    directory = tmp_path / ".codex"
    directory.mkdir()
    target = directory / "config.toml"
    original = b'[mcp_servers.memweave]\nurl = "http://127.0.0.1:8000/mcp"\n'
    target.write_bytes(original)

    with pytest.raises(ValueError, match="already configured"):
        install_config.configure(tmp_path, Path("python.exe"))
    assert target.read_bytes() == original


def test_disable_removes_generated_config_and_reinstall_clears_marker(tmp_path):
    directory = tmp_path / ".codex"
    directory.mkdir()
    target = directory / "config.toml"
    target.write_text('[mcp_servers.other]\ncommand = "other"\n', encoding="utf-8")
    python = Path("python.exe")
    assert install_config.configure(tmp_path, python)
    install_config.disable_config(tmp_path)
    assert tomllib.loads(target.read_text(encoding="utf-8")) == {"mcp_servers": {"other": {"command": "other"}}}
    assert install_config.is_disabled(tmp_path)
    assert not install_config.configure(tmp_path, python, check=True)
    install_config.disable_config(tmp_path)
    assert install_config.configure(tmp_path, python)
    assert not install_config.is_disabled(tmp_path)
    assert install_config.configure(tmp_path, python, check=True)


def test_disable_keeps_startup_wait_if_user_changed_it(tmp_path):
    assert install_config.configure(tmp_path, Path("python.exe"))
    target = tmp_path / ".codex" / "config.toml"
    target.write_text(target.read_text(encoding="utf-8").replace("5000", "7000"), encoding="utf-8")
    install_config.disable_config(tmp_path)
    assert tomllib.loads(target.read_text(encoding="utf-8")) == {"mcp_optional_startup_grace_ms": 7000}
