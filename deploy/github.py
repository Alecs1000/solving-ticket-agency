"""Production release = merge the ticket's pull request. Deterministic, no LLM.
The target repo's own CI/CD (GitHub Actions etc.) does the actual release."""
from orchestrator.repos import RepoManager


def deploy(repos: RepoManager, pr_url: str | None, dry_run: bool = True) -> str:
    if dry_run or not pr_url:
        return f"[prova] unirei la pull request {pr_url or '(nessuna PR in modalità prova)'}"
    repos.run(["gh", "pr", "merge", pr_url, "--squash", "--delete-branch"])
    return f"PR unita: {pr_url}"


def rollback(repos: RepoManager, repo_key: str, ticket_id: int, pr_url: str | None, dry_run: bool = True) -> str:
    """Revert the merged commit through a new PR, merged straight away
    (ROLLBACK is already a human-only command)."""
    if dry_run or not pr_url:
        return f"[prova] annullerei la PR {pr_url or '(nessuna)'} con una PR di revert"
    run, repo = repos.run, repos.get(repo_key)
    sha = run(["gh", "pr", "view", pr_url, "--json", "mergeCommit", "-q", ".mergeCommit.oid"]).strip()
    if not sha:
        raise RuntimeError(f"{pr_url} is not merged, nothing to revert")
    path = repos.ensure(repo_key)
    branch = f"revert/ticket-{ticket_id}"
    run(["git", "checkout", "--quiet", "-B", branch, f"origin/{repo.branch}"], cwd=path)
    run(["git", "revert", "--no-edit", sha], cwd=path)
    run(["git", "push", "--quiet", "--force", "-u", "origin", branch], cwd=path)
    url = run(["gh", "pr", "create", "--base", repo.branch, "--head", branch,
               "--title", f"Revert ticket #{ticket_id}", "--body", f"Rollback of {pr_url}"],
              cwd=path).strip().splitlines()[-1]
    run(["gh", "pr", "merge", url, "--squash", "--delete-branch"])
    return f"Revert unito: {url}"
