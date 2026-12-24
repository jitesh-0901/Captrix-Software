"""Create and verify an encrypted-at-rest PostgreSQL custom-format backup.

The destination must be a pre-provisioned encrypted persistent mount. Passwords
are read by libpq from PGPASSFILE and are never put in process arguments.
"""

import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


REQUIRED_ENV = (
    'POSTGRES_DB', 'POSTGRES_USER', 'POSTGRES_HOST', 'POSTGRES_SSLMODE', 'PGPASSFILE',
)


def _configuration():
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise RuntimeError('Missing backup configuration: ' + ', '.join(missing))
    if os.environ.get('CAPTRIX_BACKUP_ENCRYPTION_AT_REST', '').strip().lower() not in {'1', 'true', 'yes', 'on'}:
        raise RuntimeError('Set CAPTRIX_BACKUP_ENCRYPTION_AT_REST=True only after verifying the mounted backup volume is encrypted.')
    backup_dir_value = os.environ.get('CAPTRIX_BACKUP_DIR')
    if not backup_dir_value:
        raise RuntimeError('Set CAPTRIX_BACKUP_DIR to the encrypted persistent backup mount.')
    backup_dir = Path(backup_dir_value)
    if not backup_dir.is_absolute() or not backup_dir.is_dir() or not os.access(backup_dir, os.W_OK):
        raise RuntimeError('CAPTRIX_BACKUP_DIR must be an existing writable absolute directory.')
    if not Path(os.environ['PGPASSFILE']).is_file():
        raise RuntimeError('PGPASSFILE must point to a protected libpq password file.')
    return backup_dir


def _connection_args():
    return [
        '--host', os.environ['POSTGRES_HOST'],
        '--port', os.environ.get('POSTGRES_PORT', '5432'),
        '--username', os.environ['POSTGRES_USER'],
        '--dbname', os.environ['POSTGRES_DB'],
        '--no-password',
    ]


def verify(backup_path: Path) -> bool:
    pg_restore = shutil.which('pg_restore')
    if not pg_restore:
        raise RuntimeError('pg_restore must be installed on the backup runner.')
    result = subprocess.run(
        [pg_restore, '--list', str(backup_path)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def backup() -> Path:
    backup_dir = _configuration()
    pg_dump = shutil.which('pg_dump')
    if not pg_dump:
        raise RuntimeError('pg_dump must be installed on the backup runner.')
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    target = backup_dir / f'captrix-{timestamp}.dump'
    result = subprocess.run(
        [pg_dump, *_connection_args(), '--format=custom', '--compress=9', '--file', str(target)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        raise RuntimeError('pg_dump failed; no usable backup was created.')
    try:
        os.chmod(target, 0o600)
    except OSError:
        # The encrypted mount and its ACLs remain the primary access control.
        pass
    if not verify(target):
        target.unlink(missing_ok=True)
        raise RuntimeError('Backup archive verification failed; the invalid archive was removed.')
    return target


def main() -> int:
    try:
        if len(sys.argv) == 3 and sys.argv[1] == 'verify':
            path = Path(sys.argv[2])
            if not path.is_file() or not verify(path):
                print('Backup verification failed.', file=sys.stderr)
                return 1
            print(f'Backup archive verified: {path.name}')
            return 0
        if len(sys.argv) == 2 and sys.argv[1] == 'backup':
            path = backup()
            print(f'Backup created and verified: {path.name} ({path.stat().st_size} bytes)')
            return 0
        print('Usage: python postgres_backup.py backup | verify <archive.dump>', file=sys.stderr)
        return 2
    except (OSError, RuntimeError) as exc:
        print(f'Backup operation failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
