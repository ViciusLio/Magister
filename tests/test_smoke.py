import magister


def test_version_is_exposed() -> None:
    assert magister.__version__ == "0.0.1"
