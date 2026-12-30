import hashlib

from app.utils.file_security import FileSecurityValidator


def test_dangerous_filename_uses_collision_resistant_hash():
    filename = "report<>.jpg"

    sanitized = FileSecurityValidator().sanitize_filename(filename)

    expected_hash = hashlib.sha256(filename.encode()).hexdigest()[:16]
    assert sanitized == f"file_{expected_hash}.jpg"
