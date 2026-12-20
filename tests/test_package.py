import brain


def test_version_is_non_empty_string() -> None:
    assert isinstance(brain.__version__, str)
    assert brain.__version__ != ""
