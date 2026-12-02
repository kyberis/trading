"""Vercel entry point: the same FastAPI app as `arb web`.

On Vercel the function only serves: results come from ARB_RESULTS_URL (a Vercel Blob file that
the GitHub Action in .github/workflows/update-results.yml rewrites every hour). See docs/DEPLOY.md.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from arb.web.app import create_app  # noqa: E402

app = create_app(auto_update=False)
