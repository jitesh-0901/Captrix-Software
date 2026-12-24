import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import postgres_backup


def _backup_environment(monkeypatch, directory: Path):
    password_file = directory / 'pgpass'
    password_file.write_text('host:5432:db:user:secret-value', encoding='utf-8')
    monkeypatch.setenv('POSTGRES_DB', 'captrix')
    monkeypatch.setenv('POSTGRES_USER', 'backup-user')
    monkeypatch.setenv('POSTGRES_HOST', 'db.internal')
    monkeypatch.setenv('POSTGRES_SSLMODE', 'require')
    monkeypatch.setenv('POSTGRES_PASSWORD', 'secret-value')
    monkeypatch.setenv('PGPASSFILE', str(password_file))
    monkeypatch.setenv('CAPTRIX_BACKUP_DIR', str(directory))
    monkeypatch.setenv('CAPTRIX_BACKUP_ENCRYPTION_AT_REST', 'True')


def test_backup_command_uses_pgpass_file_and_verifies_created_archive(monkeypatch):
    with tempfile.TemporaryDirectory() as temp_dir:
        directory = Path(temp_dir)
        _backup_environment(monkeypatch, directory)
        monkeypatch.setattr(postgres_backup.shutil, 'which', lambda name: f'/fake/{name}')
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            if args[0].endswith('pg_dump'):
                target = Path(args[args.index('--file') + 1])
                target.write_bytes(b'valid-custom-archive-test-payload')
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(postgres_backup.subprocess, 'run', fake_run)
        archive = postgres_backup.backup()

        assert archive.is_file()
        assert archive.stat().st_size > 0
        assert len(calls) == 2
        assert '--no-password' in calls[0]
        assert 'secret-value' not in ' '.join(calls[0])
        assert calls[1][1] == '--list'
        assert calls[1][2] == str(archive)


def test_backup_refuses_unconfirmed_encryption(monkeypatch):
    with tempfile.TemporaryDirectory() as temp_dir:
        directory = Path(temp_dir)
        _backup_environment(monkeypatch, directory)
        monkeypatch.setenv('CAPTRIX_BACKUP_ENCRYPTION_AT_REST', 'False')
        with pytest.raises(RuntimeError, match='encrypted'):
            postgres_backup._configuration()
