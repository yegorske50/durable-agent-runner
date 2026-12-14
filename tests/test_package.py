import durable_agent_runner


def test_exposes_version() -> None:
    assert durable_agent_runner.__version__ == "0.1.0"
