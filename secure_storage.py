from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional

import sqlcipher3


class EncryptedTextFileTooLarge(ValueError):
    pass


def get_encryption_key() -> str:
    key = os.getenv("BOT_DATABASE_KEY", "")
    if len(key) != 64:
        raise RuntimeError(
            "BOT_DATABASE_KEY must be set to exactly 64 hexadecimal characters "
            "(32 random bytes)."
        )
    try:
        key_bytes = bytes.fromhex(key)
    except ValueError as exc:
        raise RuntimeError(
            "BOT_DATABASE_KEY must contain only hexadecimal characters."
        ) from exc
    if len(key_bytes) != 32:
        raise RuntimeError("BOT_DATABASE_KEY must encode exactly 32 bytes.")
    return key_bytes.hex()


def _open_encrypted_database(path: Path, key: str) -> sqlcipher3.Connection:
    connection = sqlcipher3.connect(str(path), timeout=30)
    try:
        connection.execute(f"""PRAGMA key = "x'{key}'" """)
        version = connection.execute("PRAGMA cipher_version").fetchone()
        if not version or not version[0]:
            raise RuntimeError(
                "The installed SQLite library does not support SQLCipher."
            )
        return connection
    except Exception:
        connection.close()
        raise


def _verify_encrypted_text_file(path: Path, key: str) -> None:
    connection = _open_encrypted_database(path, key)
    try:
        connection.execute(
            "SELECT sequence, content FROM encrypted_text ORDER BY sequence LIMIT 1"
        ).fetchone()
    finally:
        connection.close()


def _is_encrypted_text_file(path: Path, key: str) -> bool:
    try:
        _verify_encrypted_text_file(path, key)
    except sqlcipher3.Error:
        return False
    return True


def _is_plaintext_text_file(path: Path) -> bool:
    with path.open("rb") as source:
        sample = source.read(64 * 1024)
    try:
        text = sample.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return all(character.isprintable() or character in "\r\n\t" for character in text)


def _unwrap_nested_encrypted_text_file(path: Path, key: str) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".unwrapped",
        dir=str(path.parent),
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        connection = _open_encrypted_database(path, key)
        try:
            with temporary_path.open("wb") as target:
                for row in connection.execute(
                    "SELECT content FROM encrypted_text ORDER BY sequence"
                ):
                    target.write(bytes(row[0]))
        finally:
            connection.close()

        if not _is_plaintext_text_file(temporary_path) and _is_encrypted_text_file(
            temporary_path, key
        ):
            os.replace(str(temporary_path), str(path))
    finally:
        for suffix in ("", "-journal", "-wal", "-shm"):
            temporary_file = Path(str(temporary_path) + suffix)
            if temporary_file.exists():
                temporary_file.unlink()


def ensure_encrypted_text_file(path: Path) -> None:
    """Encrypt a plaintext file beside itself and remove it after verification."""
    encrypted_path = path.with_name(path.name + ".enc")
    key = get_encryption_key()

    if not encrypted_path.exists():
        if not path.is_file():
            return

        if _is_plaintext_text_file(path):
            parent = path.parent
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=path.name + ".",
                suffix=".encrypted",
                dir=str(parent),
            )
            os.close(descriptor)
            os.remove(temporary_name)
            temporary_path = Path(temporary_name)
            try:
                connection = _open_encrypted_database(temporary_path, key)
                try:
                    connection.execute("PRAGMA journal_mode=DELETE")
                    connection.execute("PRAGMA synchronous=FULL")
                    connection.execute(
                        """
                        CREATE TABLE encrypted_text (
                            sequence INTEGER PRIMARY KEY,
                            content BLOB NOT NULL
                        )
                        """
                    )
                    with path.open("rb") as source:
                        sequence = 0
                        while True:
                            chunk = source.read(64 * 1024)
                            if not chunk:
                                break
                            connection.execute(
                                "INSERT INTO encrypted_text(sequence, content) "
                                "VALUES (?, ?)",
                                (sequence, chunk),
                            )
                            sequence += 1
                    connection.commit()
                finally:
                    connection.close()

                _verify_encrypted_text_file(temporary_path, key)
                os.replace(str(temporary_path), str(encrypted_path))
            finally:
                for suffix in ("", "-journal", "-wal", "-shm"):
                    temporary_file = Path(str(temporary_path) + suffix)
                    if temporary_file.exists():
                        temporary_file.unlink()
        elif _is_encrypted_text_file(path, key):
            os.replace(str(path), str(encrypted_path))
        else:
            raise RuntimeError(
                f"{path.name} is neither readable plaintext nor a valid encrypted "
                "roster. Check the deployed file and BOT_DATABASE_KEY."
            )

    _verify_encrypted_text_file(encrypted_path, key)
    _unwrap_nested_encrypted_text_file(encrypted_path, key)
    _verify_encrypted_text_file(encrypted_path, key)
    if path.exists():
        path.unlink()


def read_encrypted_text_file(path: Path, max_bytes: int) -> str:
    ensure_encrypted_text_file(path)
    encrypted_path = path.with_name(path.name + ".enc")
    if not encrypted_path.is_file():
        raise FileNotFoundError(path)

    key = get_encryption_key()
    connection: Optional[sqlcipher3.Connection] = None
    try:
        connection = _open_encrypted_database(encrypted_path, key)
        size = int(
            connection.execute(
                "SELECT COALESCE(SUM(length(content)), 0) FROM encrypted_text"
            ).fetchone()[0]
        )
        if size > max_bytes:
            raise EncryptedTextFileTooLarge
        content = b"".join(
            bytes(row[0])
            for row in connection.execute(
                "SELECT content FROM encrypted_text ORDER BY sequence"
            )
        )
    finally:
        if connection is not None:
            connection.close()

    text = content.decode("utf-8-sig", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")
