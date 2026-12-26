"""Installer checks using fake SSH/sudo and temporary config, never real HA."""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def run(*args, env=None):
    return subprocess.run(args, text=True, capture_output=True, env=env, check=False)

def test_dry_run_does_not_invoke_ssh(tmp_path):
    ssh = tmp_path / "ssh"
    ssh.write_text("#!/bin/sh\nexit 99\n")
    ssh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = run(
        "bash", str(ROOT / "install.sh"), "user@fixture", "demo config", "--dry-run", env=env
    )
    assert result.returncode == 0, result.stderr
    assert "удалённых операций нет" in result.stdout

def test_install_validates_target_and_preserves_backup(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, script in {
        "sudo": '#!/bin/sh\nexec "$@"\n',
        "docker": "#!/bin/sh\nexit 97\n",
        # The target installer runs on Linux; this mock makes the fixture portable.
        "stat": '#!/bin/sh\nprintf "%s:%s\\n" "$(id -u)" "$(id -g)"\n',
    }.items():
        helper = bin_dir / name
        helper.write_text(script)
        helper.chmod(0o755)
    stage = tmp_path / "stage"
    stage.mkdir()
    script = stage / "remote_install.sh"
    shutil.copy(ROOT / "scripts" / "remote_install.sh", script)
    src = stage / "yandex_bus_arkhangelsk"
    (src / "www").mkdir(parents=True)
    (src / "manifest.json").write_text("{}")
    (src / "www" / "yandex-bus-card.js").write_text("new card")
    target = tmp_path / "ha configuration"
    target.mkdir()
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    missing = run("bash", str(script), str(target), "false", env=env)
    assert missing.returncode != 0
    assert not (target / "custom_components").exists()
    (target / "configuration.yaml").write_text("")
    old = target / "custom_components" / "yandex_bus_arkhangelsk"
    old.mkdir(parents=True)
    (old / "manifest.json").write_text("old")
    legacy = target / "www" / "yandex-bus-card.js"
    legacy.parent.mkdir()
    legacy.write_text("old card")
    result = run("bash", str(script), str(target), "false", env=env)
    assert result.returncode == 0, result.stderr
    assert (old / "manifest.json").read_text() == "{}"
    assert legacy.read_text() == "new card"
    backup, = target.glob(".transport-backup.*")
    assert (backup / "yandex_bus_arkhangelsk" / "manifest.json").read_text() == "old"
    assert (backup / "yandex-bus-card.js").read_text() == "old card"
    assert not list(target.glob(".transport-install.*"))

def test_remote_config_path_is_quoted(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "ssh.log"
    ssh = bin_dir / "ssh"
    ssh.write_text(
        '#!/bin/sh\nfor last do :; done\nprintf "%s\\n" "$last" >> "$SSH_LOG"\n'
        'case "$last" in mktemp*) echo /tmp/yandex-transport.test123;; esac\n'
    )
    scp = bin_dir / "scp"
    scp.write_text("#!/bin/sh\nexit 0\n")
    for helper in (ssh, scp):
        helper.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "SSH_LOG": str(log)}
    config = "demo's config with spaces"
    result = run("bash", str(ROOT / "install.sh"), "user@fixture", config, env=env)
    assert result.returncode == 0, result.stderr
    remote = next(line for line in log.read_text().splitlines() if line.startswith("bash "))
    assert shlex.split(remote) == [
        "bash", "/tmp/yandex-transport.test123/remote_install.sh", config, "false",
    ]
