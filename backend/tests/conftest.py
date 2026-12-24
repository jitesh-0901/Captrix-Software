import pytest


@pytest.fixture(autouse=True)
def use_development_mode_for_unit_tests(settings):
    """pytest-django disables DEBUG globally; restore the explicit test settings.

    Production behavior is covered by tests that use override_settings(DEBUG=False).
    """
    settings.DEBUG = True
