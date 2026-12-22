"""Static checks of install.sh: root must never execute code from a tree the service user can write."""
import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SH = open(os.path.join(HERE, "..", "install.sh"), encoding="utf-8").read()
LINUX = SH.split("[ \"$(id -u)\" -eq 0 ] || { echo \"Hãy chạy bằng root", 1)[1]


def wrapper() -> str:
    m = re.search(r"cat > /usr/local/bin/pfh-agent <<'WRAPEOF'\n(.*?)\nWRAPEOF\n", LINUX, re.S)
    assert m, "root-owned launcher missing"
    return m.group(1)


def test_installer_and_wrapper_parse():
    assert subprocess.run(["sh", "-n", os.path.join(HERE, "..", "install.sh")]).returncode == 0
    p = subprocess.run(["sh", "-n"], input=wrapper().encode(), capture_output=True)
    assert p.returncode == 0, p.stderr


def test_no_symlink_into_service_owned_tree():
    assert not re.search(r"ln\s+-s\S*\s+/opt/pfh-agent", SH)
    assert "rm -f /usr/local/bin/pfh-agent" in LINUX  # an old symlink must go before the launcher is written
    assert "chmod 755 /usr/local/bin/pfh-agent" in LINUX


def test_reinstall_rebuilds_tree_as_root_before_any_chown():
    rm = LINUX.index("rm -rf /opt/pfh-agent")
    venv = LINUX.index("python3 -m venv /opt/pfh-agent")
    pip = LINUX.index("/opt/pfh-agent/bin/pip install")
    chown = LINUX.index("chown -R pfh-agent /opt/pfh-agent")
    assert rm < venv < pip < chown
    assert LINUX.count("/opt/pfh-agent/bin/pip") == 2  # both in the fresh, root-owned tree


def test_chown_only_when_service_user_and_self_update_enabled():
    i = LINUX.index("chown -R pfh-agent /opt/pfh-agent")
    ctx = LINUX[max(0, i - 400):i]
    assert 'if [ -z "$NO_AUTO_UPDATE" ]' in ctx and "RUN_USER=pfh-agent" in ctx
    assert LINUX.count("chown -R pfh-agent /opt/pfh-agent") == 1
    assert "PFH_NO_AUTO_UPDATE=1" in LINUX  # opt-out is persisted in /etc/pfh-agent.env


def test_installer_pairs_through_the_launcher_not_the_venv():
    assert "/usr/local/bin/pfh-agent pair --server" in LINUX
    assert not re.search(r"/opt/pfh-agent/bin/pfh-agent\s+pair", LINUX.replace(wrapper(), ""))


def test_wrapper_drops_privileges_and_refuses_unsafe_trees():
    w = wrapper()
    assert 'exec runuser $SS -u "$SVC"' in w
    assert "-perm -0020" in w and "! -user root" in w and '-L "$DIR"' in w
    assert 'if [ "$unsafe" = 0 ]; then exec "$BIN" "$@"; fi' in w  # root-owned tree: safe to run directly
    assert "runuser $SS -u \"$SVC\" -- env -i" in w and "--env-file \"$T/env\"" in w  # pair runs unprivileged
    assert "systemctl restart pfh-agent" in w  # root-only work stays in the launcher
    # the launcher itself never calls the venv as root before the ownership check
    assert w.index('if [ "$(id -u)" -ne 0 ]') < w.index("unsafe=0") < w.index('if [ "$unsafe" = 0 ]')
    assert w.count('exec "$BIN"') == 2  # non-root user, and root with a root-owned tree; nothing else


def test_pair_server_value_is_strictly_validated():
    import re
    w = open(os.path.join(os.path.dirname(__file__), "..", "install.sh"), encoding="utf-8").read()
    m = re.search(r"grep -Eqx '([^']+)'", w)
    assert m
    rx = re.compile(m.group(1).replace("\\[", "\\[").replace("\\]", "\\]"))
    for ok in ("https://print.example.com", "http://100.1.2.3:8000", "http://[fd7a::1]:8000", "https://a.b/p/x"):
        assert rx.fullmatch(ok), ok
    for bad in ("https://x`id`", "https://x/$(id)", "https://x;id", "https://x y"):
        assert not rx.fullmatch(bad), bad
