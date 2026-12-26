"""The server hands out its own skills (SEP-2640), over the real transport."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests import transport_harness as th

SKILLS = Path(__file__).resolve().parents[2] / "skills"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "modern"])
async def test_a_client_can_read_the_engram_skill_from_the_server(monkeypatch, legacy) -> None:
    th.authorize(monkeypatch, subject="github:skills", client_id="client-skills")
    async with th.serve() as url:
        conn = await th.connect(url, legacy=legacy)
        try:
            listed = {str(r.uri) for r in (await conn._client.list_resources()).resources}
            assert {"skill://engram/SKILL.md", "skill://chunk-work/SKILL.md"} <= listed
            got = await conn._client.read_resource("skill://engram/SKILL.md")
            served = got.contents[0].text
        finally:
            await conn.close()
    on_disk = (SKILLS / "engram" / "SKILL.md").read_bytes().decode("utf-8")
    assert served == on_disk, "the served skill must be the repo's file, byte for byte"


def test_no_skills_folder_means_no_extension_not_a_crash(monkeypatch, tmp_path) -> None:
    from engram_server import app

    monkeypatch.setattr(app.settings, "skills_dir", str(tmp_path / "absent"))
    assert app._skill_extensions() == []
    broken = tmp_path / "broken" / "bad"
    broken.mkdir(parents=True)
    (broken / "SKILL.md").write_text("no frontmatter here")
    monkeypatch.setattr(app.settings, "skills_dir", str(tmp_path / "broken"))
    assert app._skill_extensions() == []
    monkeypatch.setattr(app.settings, "skills_dir", "")
    assert len(app._skill_extensions()) == 1


def test_ui_extension_is_declared_only_when_switched_on(monkeypatch) -> None:
    from mcp.server.mcpserver import MCPServer

    from engram_server import app

    monkeypatch.setattr(app.settings, "widget", True)
    monkeypatch.setattr(app.settings, "advertise_ui_extension", False)
    assert app._ui_extension() == []
    monkeypatch.setattr(app.settings, "advertise_ui_extension", True)
    declared = MCPServer("probe", extensions=app._ui_extension()).extensions
    assert "io.modelcontextprotocol/ui" in declared
    monkeypatch.setattr(app.settings, "widget", False)
    assert app._ui_extension() == [], "no widgets served means nothing to declare"
