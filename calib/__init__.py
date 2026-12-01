"""Drive ArmorerLabs/break-your-agents-memory's live calibration on Claude models.

Everything here sits outside the lab. The lab (pinned at 30bcfdf under
third_party/) is used through its public entry points: ``lab.run.main`` and
``lab.gateway.Gateway``. Its scorer, pass rule and scenarios are not touched.
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LAB_ROOT = REPO_ROOT / "third_party" / "break-your-agents-memory"
RUNS_DIR = REPO_ROOT / "runs"
CACHES_DIR = REPO_ROOT / "caches"
RESULTS_DIR = REPO_ROOT / "results"

# Anthropic's OpenAI SDK compatibility endpoint (Chat Completions shape).
ANTHROPIC_OPENAI_BASE_URL = "https://api.anthropic.com/v1"
