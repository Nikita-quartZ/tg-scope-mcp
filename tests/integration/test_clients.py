import json
import tomllib

import pytest
from pydantic import ValidationError

from tg_scope.adapters.clients import Client, ClientEdit, ClientSettings
from tg_scope.domain.models import Conflict, Denied

EXAMPLE = """# настройки разработчика
model = "example"
[mcp_servers.tg-scope]
command = "/fake/tg-scope"
args = ["mcp"]
disabled_tools = ["unrelated"]
[mcp_servers.other]
command = "other"
"""


def setup_file(home):
    config = ClientSettings(home)
    path = config.paths["codex"]
    path.parent.mkdir()
    path.write_text(EXAMPLE)
    return config, path


def test_codex_roundtrip_only_tg_scope(tmp_path):
    config, path = setup_file(tmp_path)
    initial = config.run(Client(client="codex"))
    assert set(initial["modes"].values()) == {"inherit"}
    assert "command" not in str(initial)
    for mode in ["ask", "allow", "deny", "ask"]:
        edits = {
            "listing": "allow",
            "reading": mode,
            "changes": "deny" if mode == "deny" else "ask",
        }
        initial = config.run(
            ClientEdit(client="codex", edits=edits, version=initial["version"], confirmed=True)
        )
        assert initial["modes"] == edits
        result = tomllib.loads(path.read_text())
        assert result["model"] == "example" and "# настройки разработчика" in path.read_text()
        assert result["mcp_servers"]["other"] == {"command": "other"}
        server = result["mcp_servers"]["tg-scope"]
        assert server["tools"]["list_chats"]["approval_mode"] == "approve"
        assert server["command"] == "/fake/tg-scope" and server["args"] == ["mcp"]
        for tool in ["updates", "history", "context", "search", "read_media"]:
            if mode == "deny":
                assert tool in server["disabled_tools"]
            else:
                assert tool not in server["disabled_tools"]
                assert server["tools"][tool]["approval_mode"] == (
                    "prompt" if mode == "ask" else "approve"
                )
        assert "unrelated" in server["disabled_tools"]
        for name in ("request_access", "request_client_mode"):
            if mode == "deny":
                assert name in server["disabled_tools"]
            else:
                assert name not in server["disabled_tools"]
                assert server["tools"][name]["approval_mode"] == "prompt"
        assert path.stat().st_mode & 0o777 == 0o600


def test_old_configuration_and_unapproved_changes(tmp_path):
    config, path = setup_file(tmp_path)
    old = config.run(Client(client="codex"))
    data = {
        "client": "codex",
        "version": old["version"],
        "edits": {"reading": "allow"},
        "confirmed": True,
    }
    for invalid in [
        {"confirmed": False},
        {"confirmed": 1},
        {"edits": {"changes": "allow"}},
        {"client": "other"},
        {"edits": {"unknown": "deny"}},
        {"path": "other"},
    ]:
        with pytest.raises(ValidationError):
            ClientEdit.model_validate(data | invalid)
    path.write_text(EXAMPLE + "# changed\n")
    with pytest.raises(Conflict):
        config.run(ClientEdit.model_validate(data))
    assert path.read_text() == EXAMPLE + "# changed\n"
    target = path.rename(path.with_suffix(".old"))
    path.symlink_to(target)
    with pytest.raises(Denied):
        config.run(Client(client="codex"))


def test_codex_explicit_allow_list_is_respected(tmp_path):
    config, path = setup_file(tmp_path)
    path.write_text(EXAMPLE.replace("args =", 'enabled_tools = ["list_chats"]\nargs ='))
    cfg = config.run(Client(client="codex"))
    assert cfg["modes"]["reading"] == "deny"
    with pytest.raises(Denied):
        config.run(
            ClientEdit(
                client="codex", edits={"reading": "allow"}, version=cfg["version"], confirmed=True
            )
        )


def test_claude_only_changes_explicit_tg_scope_rules(tmp_path):
    config = ClientSettings(tmp_path)
    path = config.paths["claude"]
    assert not config.run(Client(client="claude"))["installed"]
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "language": "ru",
                "permissions": {
                    "deny": ["mcp__other__data"],
                    "allow": ["Bash(git status)", "mcp__tg-scope__history"],
                },
            }
        )
    )
    cfg = config.run(Client(client="claude"))
    assert cfg["modes"]["reading"] == "mixed"
    for mode in ["deny", "allow", "ask"]:
        edits = {"listing": "allow", "reading": mode, "changes": "ask"}
        cfg = config.run(
            ClientEdit(client="claude", edits=edits, version=cfg["version"], confirmed=True)
        )
        assert cfg["modes"] == edits
        result = json.loads(path.read_text())
        assert result["language"] == "ru"
        permissions = result["permissions"]
        assert "mcp__other__data" in permissions["deny"]
        assert "Bash(git status)" in permissions["allow"]
        assert "mcp__tg-scope__request_access" in permissions["ask"]
        assert "mcp__tg-scope__request_client_mode" in permissions["ask"]
        assert "mcp__tg-scope__configure_codex" not in permissions["ask"]
        for tool in ["history", "context", "search", "updates", "read_media"]:
            rule = "mcp__tg-scope__" + tool
            assert rule in permissions[mode]
            assert sum(rule in arr for arr in permissions.values()) == 1


def test_empty_settings_paths_use_the_home_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.setenv(name, "")
    assert ClientSettings.local().paths == ClientSettings(tmp_path).paths


def test_malformed_config_cannot_be_rewritten(tmp_path):
    settings, file = setup_file(tmp_path)
    before = EXAMPLE.replace('["unrelated"]', '"unrelated"')
    file.write_text(before)
    with pytest.raises(Denied):
        settings.run(Client(client="codex"))
    assert file.read_text() == before
    file = settings.paths["claude"]
    file.parent.mkdir()
    before = json.dumps({"permissions": {"ask": "invalid"}})
    file.write_text(before)
    with pytest.raises(Denied):
        settings.run(Client(client="claude"))
    assert file.read_text() == before


@pytest.mark.parametrize("restriction", ["mcp__tg-scope", "mcp__tg-scope__*", "mcp__*", "*"])
def test_claude_broad_deny_wins(tmp_path, restriction):
    config = ClientSettings(tmp_path)
    path = config.paths["claude"]
    path.parent.mkdir()
    before = json.dumps({"permissions": {"deny": [restriction]}})
    path.write_text(before)
    state = config.run(Client(client="claude"))
    assert set(state["modes"].values()) == {"deny"}
    with pytest.raises(Denied):
        config.run(
            ClientEdit(
                client="claude",
                edits={"reading": "allow"},
                confirmed=True,
                version=state["version"],
            )
        )
    assert path.read_text() == before


def test_codex_has_only_native_configuration_control(tmp_path):
    config, path = setup_file(tmp_path)
    path.write_text(EXAMPLE.replace('["mcp"]', '["mcp", "--codex"]'))
    cfg = config.run(Client(client="codex"))
    for mode in ("deny", "ask"):
        cfg = config.run(
            ClientEdit(
                client="codex", edits={"changes": mode}, confirmed=True, version=cfg["version"]
            )
        )
        assert cfg["modes"]["changes"] == mode
        assert "request_access" not in path.read_text()
        assert "request_client_mode" not in path.read_text()
        assert "configure_codex" in path.read_text()


@pytest.mark.parametrize("old", ["deny", "ask", "allow"])
def test_prior_reading_rule_cannot_be_bypassed_by_media(tmp_path, old):
    config, path = setup_file(tmp_path)
    previous = ["history", "search", "context", "updates"]
    contents = EXAMPLE
    if old == "deny":
        contents = contents.replace('["unrelated"]', json.dumps(previous))
    else:
        mode = "prompt" if old == "ask" else "approve"
        for name in previous:
            contents += f'\n[mcp_servers.tg-scope.tools.{name}]\napproval_mode = "{mode}"\n'
    path.write_text(contents)
    assert config.codex_media_ready() == (old == "allow")
    assert path.read_text() == contents
    config.run(
        ClientEdit(
            client="codex", edits={"reading": "ask"}, version=config.version(path), confirmed=True
        )
    )
    assert config.codex_media_ready()
