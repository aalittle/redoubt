from redoubt.cli import main


def test_main_returns_zero_with_no_arguments() -> None:
    assert main([]) == 0
