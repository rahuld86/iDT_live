"""Authentication: users and password hashes come from the AUTH_USERS environment variable."""
import hmac
import logging
import os

from werkzeug.security import check_password_hash

logger = logging.getLogger(__name__)

# Werkzeug can verify these (generate them with ./setup_user_password.sh).
SUPPORTED_PREFIXES = ('scrypt:', 'pbkdf2:')

# Compared against when the username is unknown, so that response time does not
# reveal which usernames exist.
_DUMMY_HASH = 'pbkdf2:sha256:600000$dummysalt$' + '0' * 64


def load_users():
    """Parse AUTH_USERS: ``user:hash`` entries separated by spaces or newlines."""
    auth_users = os.getenv('AUTH_USERS', '')
    if not auth_users:
        logger.warning("AUTH_USERS environment variable not set; nobody can log in")
        return {}
    users = {}
    for entry in auth_users.replace('\n', '\n').split():
        username, sep, password_hash = entry.partition(':')
        username, password_hash = username.strip(), password_hash.strip()
        if not sep or not username or not password_hash:
            logger.warning("Ignoring malformed AUTH_USERS entry (expected user:hash)")
            continue
        if not password_hash.startswith(SUPPORTED_PREFIXES):
            logger.warning("Ignoring user '%s': unsupported hash type (use scrypt or pbkdf2 via "
                           "setup_user_password.sh)", username)
            continue
        users[username] = password_hash
    if not users:
        logger.warning("No valid users loaded from AUTH_USERS")
    return users


def verify_user(username, password):
    """True if the password matches the stored hash for ``username``."""
    users = load_users()
    stored_hash = users.get(username)
    try:
        ok = check_password_hash(stored_hash or _DUMMY_HASH, password)
    except (ValueError, TypeError):
        logger.warning("Could not verify the password hash of user '%s'", username)
        return False
    return bool(stored_hash) and hmac.compare_digest(str(ok), 'True')
