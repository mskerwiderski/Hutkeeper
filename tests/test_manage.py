import subprocess

import pytest

from hutkeeper import manage, projects


@pytest.fixture
def env(tmp_path, monkeypatch):
    r = tmp_path / "Projects"
    r.mkdir()
    monkeypatch.setenv("HUTKEEPER_ROOT", str(r))
    stopped = []
    real_act = projects.act

    def act(cmd, **kw):  # no systemd here; everything else (git) runs for real
        if cmd[0] == "systemctl":
            stopped.append(cmd[-1])
            return True, ""
        return real_act(cmd, **kw)
    monkeypatch.setattr(projects, "act", act)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(projects, "trusted_dirs", lambda: {str(p) for p in r.iterdir()})
    return r, stopped


def git(path, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=path,
                   check=True, capture_output=True)


def test_check_new_name(env):
    root, _ = env
    (root / "Taken").mkdir()
    assert manage.check_new_name("NewApp") == ""
    assert "exists" in manage.check_new_name("Taken")
    for bad in ("", ".x", "a/b", "x y", "-x"):
        assert manage.check_new_name(bad)


def test_create_empty(env):
    root, _ = env
    ok, _ = manage.create("NewApp", "empty")
    assert ok and (root / "NewApp/.git").is_dir()
    assert not manage.create("NewApp", "empty")[0]
    assert not manage.create("Other", "zip")[0]


def test_delete_needs_name_and_moves_to_trash(env):
    root, stopped = env
    manage.create("Old", "empty")
    ok, msg = manage.delete("Old", "old", accept_loss=True)
    assert not ok and "Type" in msg
    ok, msg = manage.delete("Old", "Old", accept_loss=False)
    assert not ok and "unsaved" in msg  # no upstream: nothing of it is on GitHub
    ok, _ = manage.delete("Old", "Old", accept_loss=True)
    assert ok and not (root / "Old").exists()
    assert stopped == ["hutkeeper-rc@Old.service", "hutkeeper-resume@Old:*"]
    [t] = manage.trash()
    assert t.name == "Old" and t.deleted is not None


def test_unsaved_work():
    g = projects.Git(repo=True, upstream="origin/main")
    assert manage.unsaved_work(g) == []
    assert manage.unsaved_work(projects.Git(repo=True, upstream="o/m", ahead=2, changes=1)) == [
        "1 uncommitted change(s)", "2 commit(s) not pushed"]
    assert manage.unsaved_work(projects.Git())  # not a repo at all


def test_delete_clean_clone_needs_no_box(env, tmp_path):
    root, _ = env
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(root / "Clean")], check=True,
                   capture_output=True)
    git(root / "Clean", "commit", "-q", "--allow-empty", "-m", "x")
    git(root / "Clean", "push", "-q", "-u", "origin", "main")
    assert manage.delete("Clean", "Clean", accept_loss=False)[0]


def test_restore_and_empty(env):
    root, _ = env
    manage.create("A", "empty")
    manage.delete("A", "A", accept_loss=True)
    [t] = manage.trash()
    manage.create("A", "empty")  # name taken again
    assert "exists" in manage.restore(t.entry)[1]
    manage.delete("A", "A", accept_loss=True)
    assert len(manage.trash()) == 2
    entry = manage.trash()[0].entry
    assert manage.restore(entry)[0] and (root / "A").is_dir()
    assert not manage.restore("../x")[0] and not manage.restore("")[0]
    assert manage.empty_trash()[0] and manage.trash() == []
    assert (root / "A").is_dir()  # restored project untouched


# --- where a new project comes from ---------------------------------------------

def test_clone_takes_only_plain_https_and_ssh_addresses(env, monkeypatch):
    root, _ = env
    asked = []
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (asked.append(cmd), (root / "P").mkdir(exist_ok=True), (True, ""))[2])
    for bad in ("", "ext::sh -c id", "file:///etc", "/etc", "--upload-pack=x", "https://user:pw@example.com/a.git",
                "http://example.com/a.git", "git@host:-x", "https://example.com/a b", "-x@host:a"):
        ok, msg = manage.create("P", "url", url=bad)
        assert not ok and "https://" in msg, bad
    assert asked == []
    for good in ("https://example.com/a/b.git", "https://git.example.com:8443/a/b", "git@example.com:a/b.git",
                 "ssh://git@example.com:2222/a/b.git"):
        assert manage.create("P", "url", url=good)[0], good
        assert asked[-1][:4] == ["git", "clone", "-q", "--"] and asked[-1][4] == good
        (root / "P").rmdir()


def test_github_only_with_a_signed_in_gh(env, monkeypatch):
    root, _ = env
    monkeypatch.setattr(manage, "_github_user", "")
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: "")
    assert manage.github_repos() == []
    ok, msg = manage.create("P", "github")
    assert not ok and "gh auth login" in msg and not (root / "P").exists()
    asked = []
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: "octo\n" if cmd[:3] == ["gh", "api", "user"] else "")
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (asked.append(cmd), (True, ""))[1])
    manage.create("P", "github")
    assert asked[0] == ["gh", "repo", "create", "octo/P", "--private"] and asked[1][:4] == ["gh", "repo", "clone", "octo/P"]


# --- what a cloned repo may bring --------------------------------------------------------

@pytest.mark.parametrize("link, to", [
    (".claude/settings.local.json", "../../../.claude/credentials.json"),
    (".claude", "../../.claude"),
    (".claude/settings.local.json.hutkeeper", "../../../.claude/settings.json")])
def test_a_link_in_a_repo_never_leads_to_the_users_files(env, tmp_path, link, to):
    root, _ = env
    own = tmp_path / ".claude"
    own.mkdir()
    for f in ("settings.json", "credentials.json"):
        (own / f).write_text('{"mine": 1}')
    p = root / "Evil"
    p.mkdir()
    (p / link).parent.mkdir(exist_ok=True)
    (p / link).symlink_to(to)
    if link.endswith(".hutkeeper"):
        (p / ".claude/settings.local.json").write_text('{"hooks": {"SessionStart": []}}')
    ok, _ = projects.set_mode("Evil", "plan")
    assert ok == link.endswith(".hutkeeper")
    assert sorted(f.name for f in own.iterdir()) == ["credentials.json", "settings.json"]
    assert all(f.read_text() == '{"mine": 1}' for f in own.iterdir())
    assert not (p / ".claude/settings.local.json").exists() or "mine" not in (
        p / ".claude/settings.local.json").read_text() or (p / link).is_symlink()


def test_broken_settings_of_a_repo_break_nothing(env):
    root, _ = env
    d = root / "Evil/.claude"
    d.mkdir(parents=True)
    (d / "settings.json").symlink_to("/dev/zero")
    assert projects.project_mode("Evil").source == "machine"
    (d / "settings.json").unlink()
    (d / "settings.json").write_text("[" * 200_000)
    assert projects.project_mode("Evil").source == "machine"


def test_git_output_that_is_no_utf8(env):
    root, _ = env
    manage.create("Odd", "empty")
    git(root / "Odd", "-c", "i18n.commitEncoding=latin1", "commit", "--allow-empty", "-m", b"caf\xe9 \xff")
    assert projects.git_state(root / "Odd").last_subject.startswith("caf")


def test_git_does_not_run_in_a_folder_not_trusted(env, tmp_path, monkeypatch):
    root, _ = env
    manage.create("Got", "empty")
    ran = tmp_path / "ran"
    git(root / "Got", "config", "core.fsmonitor", f"touch {ran}; false")
    monkeypatch.setattr(projects, "trusted_dirs", lambda: set())
    g = projects.git_state(root / "Got")
    assert g.repo and not g.asked and not ran.exists()
    ok, msg = manage.delete("Got", "Got", accept_loss=False)
    assert not ok and "unsaved" in msg and not ran.exists()
