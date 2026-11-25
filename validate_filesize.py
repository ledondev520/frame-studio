"""Check that tracked source files stay within the 1000-line target (hard limit: 1100 lines)."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
TARGET_LINES = 1000
MAX_LINES = 1100
SOURCE_EXTS = {'.js', '.css', '.py', '.html', '.sh'}
SKIP_DIRS = {'.git', 'vendor', '__pycache__', 'data', 'node_modules'}


def iter_source_files():
    for path in sorted(ROOT.rglob('*')):
        if not path.is_file() or path.suffix not in SOURCE_EXTS:
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        yield path, rel


def run():
    over_hard = []
    over_soft = []
    checked = 0
    for path, rel in iter_source_files():
        checked += 1
        lines = len(path.read_text(encoding='utf-8').splitlines())
        if lines > MAX_LINES:
            over_hard.append((lines, str(rel)))
        elif lines > TARGET_LINES:
            over_soft.append((lines, str(rel)))
    for lines, rel in over_soft:
        print(f'WARN {rel}: {lines} lines (target <= {TARGET_LINES}, hard limit {MAX_LINES})')
    if over_hard:
        for lines, rel in over_hard:
            print(f'FAIL {rel}: {lines} lines exceeds hard limit {MAX_LINES}; split by responsibility.', file=sys.stderr)
        sys.exit(1)
    print(f'PASS filesize check: {checked} source files all <= {MAX_LINES} lines (warnings: {len(over_soft)})')


if __name__ == '__main__':
    run()
