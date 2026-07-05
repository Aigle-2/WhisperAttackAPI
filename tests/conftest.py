"""Shared pytest fixtures for the whole test suite."""

import logging

import pytest


@pytest.fixture(autouse=True)
def _reenable_disabled_loggers() -> None:
    """Re-enable loggers disabled by import-linter's CLI logging config.

    The architecture test (tests/architecture/test_layering.py) runs the
    import-linter CLI, whose ``logging.config.dictConfig(...)`` uses
    ``disable_existing_loggers=True`` and therefore disables every logger of a
    ``src/vaivox`` module already imported at that point. Any later test that
    asserts log records via ``caplog`` would then fail — but only in full-suite
    order, never in isolation. Re-enable all real loggers before each test so
    ``caplog`` keeps seeing their records.
    """
    for logger in logging.Logger.manager.loggerDict.values():
        if isinstance(logger, logging.Logger):
            logger.disabled = False
