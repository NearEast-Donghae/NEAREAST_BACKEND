import hashlib

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

passwordHasher = PasswordHasher()
DUMMY_HASH = passwordHasher.hash("invalid-account-timing-placeholder")


def hashToken(token):
    return hashlib.sha256(token.encode()).hexdigest()


def verifyPassword(passwordHash, password):
    try:
        return passwordHasher.verify(passwordHash, password)
    except (VerificationError, InvalidHashError):
        return False
