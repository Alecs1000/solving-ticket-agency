"""LLM runners. One interface, two backends.

ClaudeCLIRunner  - headless Claude Code (`claude -p`), billed to the
                   Claude subscription (Max plan). In Docker it reads
                   CLAUDE_CODE_OAUTH_TOKEN (made once with `claude setup-token`).
AnthropicAPIRunner - Anthropic API key, structured single calls only
                   (no file tools); fallback when subscription limits hit.

Untrusted ticket text is always passed on stdin, never on the command line.
"""
import json
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Protocol

DEFAULT_MODEL = "claude-opus-5-5"


class LLMError(Exception):
    pass


@dataclass
class RunOptions:
    system: str | None = None
    json_schema: dict | None = None
    model: str = DEFAULT_MODEL
    effort: str = "medium"
    allowed_tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    mcp_config: str | None = None
    agents: dict | None = None
    cwd: str | None = None
    add_dirs: list[str] = field(default_factory=list)
    timeout_s: int = 1800


class Runner(Protocol):
    def run(self, prompt: str, opts: RunOptions) -> dict: ...


class ClaudeCLIRunner:
    def __init__(self, claude_bin: str = "claude"):
        self.claude_bin = claude_bin
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    def kill_all(self) -> int:
        """Stop every running `claude -p` (dashboard Stop button). Returns how many."""
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            p.kill()
        return len(procs)

    def build_args(self, opts: RunOptions) -> list[str]:
        args = [self.claude_bin, "-p", "--output-format", "json",
                "--model", opts.model, "--effort", opts.effort]
        if opts.system:
            args += ["--append-system-prompt", opts.system]
        if opts.json_schema:
            args += ["--json-schema", json.dumps(opts.json_schema)]
        if opts.allowed_tools:
            args += ["--allowedTools", *opts.allowed_tools]
        if opts.disallowed_tools:
            args += ["--disallowedTools", *opts.disallowed_tools]
        if opts.mcp_config:
            args += ["--mcp-config", opts.mcp_config, "--strict-mcp-config"]
        if opts.agents:
            args += ["--agents", json.dumps(opts.agents)]
        for d in opts.add_dirs:
            args += ["--add-dir", d]
        return args

    def run(self, prompt: str, opts: RunOptions) -> dict:
        proc = subprocess.Popen(
            self.build_args(opts), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", cwd=opts.cwd,
        )
        with self._lock:
            self._procs.add(proc)
        try:
            stdout, stderr = proc.communicate(prompt, timeout=opts.timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise LLMError(f"claude timed out after {opts.timeout_s} s")
        finally:
            with self._lock:
                self._procs.discard(proc)
        if proc.returncode < 0:  # killed by a signal: the Stop button
            raise LLMError("fermato dall'utente")
        if proc.returncode != 0:
            raise LLMError(f"claude exited {proc.returncode}: {(stderr or stdout)[-2000:]}")
        try:
            envelope = json.loads(stdout)
        except json.JSONDecodeError as e:
            raise LLMError(f"non-JSON output from claude: {stdout[-500:]}") from e
        if envelope.get("is_error"):
            raise LLMError(f"claude reported error: {envelope.get('result')}")
        if opts.json_schema:
            if isinstance(envelope.get("structured_output"), dict):
                return envelope["structured_output"]
            try:
                return json.loads(envelope.get("result", ""))
            except json.JSONDecodeError as e:
                raise LLMError("structured output missing") from e
        return {"text": envelope.get("result", "")}


class AnthropicAPIRunner:
    """Single structured call. File/MCP tool options are not supported here."""

    def __init__(self, api_key: str | None = None):
        import anthropic
        self.client = anthropic.Anthropic(api_key=api_key or None)

    def kill_all(self) -> int:
        return 0  # single HTTP calls; nothing long-running to stop

    def run(self, prompt: str, opts: RunOptions) -> dict:
        if opts.allowed_tools or opts.mcp_config or opts.agents:
            raise LLMError("API runner has no file/MCP tools; use the CLI runner for agent work")
        kwargs: dict = {
            "model": opts.model,
            "max_tokens": 16000,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": opts.effort},
        }
        if opts.system:
            kwargs["system"] = opts.system
        if opts.json_schema:
            kwargs["output_config"]["format"] = {"type": "json_schema", "schema": opts.json_schema}
        resp = self.client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            raise LLMError("model refused the request")
        text = "".join(b.text for b in resp.content if b.type == "text")
        return json.loads(text) if opts.json_schema else {"text": text}


def make_runner(backend: str, claude_bin: str = "claude", api_key: str | None = None) -> Runner:
    if backend == "api":
        return AnthropicAPIRunner(api_key)
    return ClaudeCLIRunner(claude_bin)
