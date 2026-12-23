#!/usr/bin/env python3
"""Process screenshots in a private per-session directory; no network access."""
import os
from pathlib import Path
import subprocess
import sys
import time

spool, tessdata = map(Path, sys.argv[1:])
env = os.environ.copy()
env['OMP_THREAD_LIMIT'] = '1'
while True:
    for ready in spool.glob('*.ready'):
        ready.unlink(missing_ok=True)
        png = ready.with_suffix('.png')
        try:
            result = subprocess.run(['tesseract', str(png), 'stdout', '--tessdata-dir',
                                     str(tessdata), '-l', 'eng', '--psm', '6'],
                                    capture_output=True, timeout=10, env=env)
            if result.returncode:
                print(result.stderr.decode(errors='replace'), file=sys.stderr, flush=True)
            text = result.stdout if result.returncode == 0 else b''
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f'OCR: {error}', file=sys.stderr, flush=True)
            text = b''
        temporary = ready.with_suffix('.tmp')
        temporary.write_bytes(text)
        temporary.replace(ready.with_suffix('.txt'))
    time.sleep(0.025)
