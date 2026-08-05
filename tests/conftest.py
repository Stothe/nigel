import os
import sys

# Make the repo root importable (e.g. `import nigel_api`) regardless of invocation cwd/mode.
_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)
