from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

spec = spec_from_file_location("audit_dependencies", Path("scripts/audit_dependencies.py"))
module = module_from_spec(spec)
spec.loader.exec_module(module)


def test_pillow_exception_is_scoped_and_expires():
    lock = "pillow==13.0.0\n"
    assert module.EXCEPTION in module.audit_args(date(2026, 12, 28), lock)
    assert module.EXCEPTION not in module.audit_args(date(2027, 1, 15), lock)
    assert module.EXCEPTION not in module.audit_args(date(2026, 12, 28), "pillow==13.1.0\n")
