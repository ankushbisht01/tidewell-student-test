from tidewell import policy


def pytest_sessionstart(session):
    policy.ensure(reason="pytest")
