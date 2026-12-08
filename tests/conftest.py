from datetime import date

import pytest

from eligibility.config import load_config
from eligibility.models import Enrollment

AS_OF = date(2026, 12, 1)


@pytest.fixture
def cfg():
    return load_config()


@pytest.fixture
def make():
    """Build a valid enrollment, overriding any field."""
    counter = iter(range(2, 10_000))

    def _make(**kw) -> Enrollment:
        base = {
            "row_num": next(counter), "member_id": "E1", "subscriber_id": "E1", "relationship": "EE",
            "first_name": "Ana", "last_name": "Lee", "ssn": "912345678", "dob": date(1990, 1, 1),
            "gender": "F", "plan_code": "MED-PPO", "tier": "EE", "effective_date": date(2026, 1, 1),
            "termination_date": None, "zip_code": "07030",
        }
        base.update(kw)
        return Enrollment(**base)

    return _make
