"""Agent 3: apply the approved plan in the ticket's worktree with subagents.
Tests are run afterwards by the pipeline (the repo's own test command), not here:
Bash stays off because ticket text is untrusted input."""
from agents.llm import RunOptions, Runner
from agents.planner import context_prompt

SYSTEM = (
    "You apply an approved execution plan to the repo in the working directory. "
    "Follow the plan exactly; do not widen scope. Delegate code edits to the coder "
    "subagent, have migration-guard review any database schema or migration change, and "
    "code-reviewer check the diff against the plan. Add or update automated tests when "
    "the repo has them. Do not commit; the pipeline commits and opens the pull request. "
    "Write every human-readable text field (summary, notes) in Italian."
)

SUBAGENTS = {
    "coder": {
        "description": "Edits source files for one plan step.",
        "prompt": "Make the minimal change for the step you are given. Keep the existing naming, style and structure.",
        "tools": ["Read", "Edit", "Write", "Grep", "Glob"],
    },
    "migration-guard": {
        "description": "Reviews database schema / migration changes for data safety.",
        "prompt": "Review schema and migration edits. Reject anything destructive (dropped columns, type narrowing) unless the plan says so. Report risks.",
        "tools": ["Read", "Grep", "Glob"],
    },
    "code-reviewer": {
        "description": "Checks the changes match the plan, no scope creep, no obvious bugs.",
        "prompt": "Compare the changes to the plan. List deviations and bugs, one line each.",
        "tools": ["Read", "Grep", "Glob"],
    },
}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "files_changed", "notes"],
    "properties": {
        "summary": {"type": "string"},
        "files_changed": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
    },
}

TOOLS = ["Read", "Edit", "Write", "Grep", "Glob", "Task"]
DENY = ["Bash", "WebFetch", "WebSearch"]


def execute(runner: Runner, ticket: dict, plan: dict, workdir: str, fix_notes: str | None = None,
            context=None) -> dict:
    prompt = f"Ticket #{ticket['id']}: {ticket['title']}\n\nApproved plan:\n{plan}\n"
    if fix_notes:
        prompt += f"\nThe repo's tests failed on the previous attempt. Fix this (test output):\n{fix_notes}\n"
    prompt += context_prompt(context)
    return runner.run(prompt, RunOptions(
        system=SYSTEM, json_schema=SCHEMA, effort="high", cwd=workdir,
        allowed_tools=TOOLS, disallowed_tools=DENY, agents=SUBAGENTS, add_dirs=[str(d) for _, d in context or []],
    ))
