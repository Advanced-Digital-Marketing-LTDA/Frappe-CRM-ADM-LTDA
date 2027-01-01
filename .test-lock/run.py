"""Entry point. A lock that cannot check refuses (exit 2)."""
import sys
import traceback
from pathlib import Path

# Bytecode written into an installed .test-lock/ would leave the tree dirty and block every push.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from testlock.cli import main

    code = main()
except SystemExit:
    raise
except BaseException:
    traceback.print_exc()
    print("test-lock could not check this, so it refuses it.", file=sys.stderr)
    code = 2
sys.exit(code)
