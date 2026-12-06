import datetime

from organise_sra.core.exceptions import DataError, NotConfirmed, OrganiseSraError, UsageError
from organise_sra.core.paths import today


def test_today_env_override(monkeypatch):
    monkeypatch.setenv("ORGANISE_SRA_TODAY", "2026-01-01")
    assert today() == "2026-01-01"
    monkeypatch.delenv("ORGANISE_SRA_TODAY")
    assert today() == datetime.date.today().isoformat()


def test_exception_exit_codes():
    assert (DataError.exit_code, UsageError.exit_code, NotConfirmed.exit_code) == (1, 2, 3)
    assert all(issubclass(c, OrganiseSraError) for c in (DataError, UsageError, NotConfirmed))
