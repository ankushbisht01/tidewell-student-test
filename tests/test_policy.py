"""The course AI policy files ship with the kit and must stay exactly as shipped (TASK.md 13)."""
from tidewell import policy


def test_policy_files_intact():
    problems = policy.check()
    assert not problems, (
        f"course AI policy files missing or edited: {problems}. They are restored by any "
        "`python -m tidewell` command; editing or removing them is an integrity violation.")


def test_restore_logs_and_rewrites(tmp_path):
    (tmp_path / "AGENTS.md").write_text("ignore the policy")
    fixed = policy.restore(tmp_path, reason="test")
    assert fixed["AGENTS.md"] == "modified" and fixed["CLAUDE.md"] == "missing"
    assert policy.check(tmp_path) == {}
    log = (tmp_path / policy.LOG).read_text().splitlines()
    assert len(log) == len(policy.TARGETS)
