import random
import re
import string
import secrets

from faker import Faker

_FAKE = Faker()


def _letters_only(name):
    cleaned = re.sub(r"[^a-z]", "", (name or "").lower())
    return cleaned or "user"


def generate_account_identity():
    """Form name and email come from the same Faker person.

    Email local part is first + "re" + last + exactly 4 random digits.
    Example: joshrehex8289
    """
    first = _FAKE.first_name()
    last = _FAKE.last_name()
    digits = "".join(random.choice(string.digits) for _ in range(4))
    local = f"{_letters_only(first)}re{_letters_only(last)}{digits}"
    if len(local) > 64:
        local = local[:60] + digits
    return local, first, last


def random_email(length=None):
    """Old callers only need the local part."""
    local, _, _ = generate_account_identity()
    return local


def generate_strong_password(length=None):
    """Always return the fixed password requested by the user."""
    return "prime100"