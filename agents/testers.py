"""Tests = the repo's own test command (config/repos.yaml `test`), run in the
ticket's worktree. Deterministic and free: no LLM tokens spent here."""
import subprocess

OUTPUT_TAIL = 4000


def run_tests(command: str, workdir: str, timeout_s: int = 1800) -> dict:
    """-> {"passed", "ran", "output"}; ran=False when the repo has no test command."""
    if not command.strip():
        return {"passed": True, "ran": False, "output": "nessun comando di test configurato"}
    try:
        proc = subprocess.run(command, shell=True, cwd=workdir, capture_output=True, text=True,
                              timeout=timeout_s, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"passed": False, "ran": True, "output": f"test interrotti dopo {timeout_s} s"}
    out = (proc.stdout + "\n" + proc.stderr).strip()
    return {"passed": proc.returncode == 0, "ran": True, "output": out[-OUTPUT_TAIL:]}
