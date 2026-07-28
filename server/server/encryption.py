import os
from cryptography.fernet import Fernet, InvalidToken
from server.logger import logger

_FERNET_KEY = os.environ.get('FERNET_KEY')
_fernet = None


def _get_fernet():
    global _fernet, _FERNET_KEY
    if _fernet is not None:
        return _fernet
    if not _FERNET_KEY:
        logger.warning("FERNET_KEY not set -- passwords stored unencrypted. "
                        "Generate one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"")
        return None
    try:
        _fernet = Fernet(_FERNET_KEY.encode() if isinstance(_FERNET_KEY, str) else _FERNET_KEY)
        return _fernet
    except Exception as e:
        logger.error(f"Invalid FERNET_KEY: {e}")
        return None


def encrypt_value(plaintext: str) -> str:
    """Encrypt a string value. Returns the ciphertext or the original value if encryption is unavailable."""
    if not plaintext:
        return plaintext
    f = _get_fernet()
    if f is None:
        return plaintext
    return f.encrypt(plaintext.encode()).decode()


def decrypt_value(ciphertext: str) -> str:
    """Decrypt a string value. Falls back to returning the raw value if it wasn't encrypted."""
    if not ciphertext:
        return ciphertext
    f = _get_fernet()
    if f is None:
        return ciphertext
    try:
        return f.decrypt(ciphertext.encode()).decode()
    except InvalidToken:
        # Value is likely plaintext from before encryption was enabled
        return ciphertext
