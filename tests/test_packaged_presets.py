"""A new project uses the installed presets and image definitions."""

from pathlib import Path

from subagent import cli, config, container_driver, vm_build
from subagent.commands import init


def test_named_preset_ignores_installed_callers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(init, "detect_subscription_clis", lambda: ["claude", "codex", "grok"])
    monkeypatch.setattr(init, "os_boundary_refusal", lambda driver: None)
    dest = tmp_path / "config.toml"
    assert cli.main(["init", "--yes", "--from", "deepseek-container", "--path", str(dest)]) == 0
    settings = config.load(extra=dest)
    assert list(settings.providers) == ["deepseek"]
    worker = settings.provider()
    assert worker.driver == "dsh"
    assert worker.model == "deepseek-flash"
    assert worker.extra["isolation"] == "container"
    assert worker.base_url and worker.api_key_envs == ("DEEPSEEK_API_KEY",)
    assert container_driver.verify_image_tag(worker, settings.vm) == "subagent-verify-py:v1"


def test_default_image_context_does_not_come_from_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "images").mkdir()
    seen = []

    def fake_build(images_dir, lock_path, only):
        seen.append(images_dir)
        return {}

    monkeypatch.setattr(vm_build, "build_images", fake_build)
    assert cli.main(["vm", "build-images", "--only", "dsh"]) == 0
    assert seen[0].is_absolute()
    for asset in ("pins.toml", "Containerfile.verify-py", "Containerfile.dsh", "dsh-package-lock.json"):
        assert (seen[0] / asset).is_file()
    assert cli.main(["vm", "build-images", "--images-dir", "custom"]) == 0
    assert seen[1] == Path("custom")
