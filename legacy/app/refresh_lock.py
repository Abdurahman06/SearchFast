"""OS-released per-source locks prevent two workers from advancing one queue."""
import hashlib
import os
from pathlib import Path


class SourceLock:
    def __init__(self, database_path, source):
        folder = Path(database_path).resolve().parent / 'refresh-locks'
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / (hashlib.sha256(source.encode()).hexdigest()[:20] + '.lock')
        self.file = None

    def __enter__(self):
        self.file = self.path.open('a+b')
        self.file.seek(0, 2)
        if not self.file.tell():
            self.file.write(b'0')
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError('Магазин уже обновляется другим процессом') from None
        return self

    def __exit__(self, *_):
        self.file.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        self.file.close()
