"""Calls Claude through the Claude Code program on this computer (the user's own plan, no API key). JSON answers only.

Claude gets no tools of its own here: it can only name a check, and our code runs it. In production this is the Claude API or the
Claude Agent SDK, with the checks as tools.
"""
import glob
import json
import os
import shutil
import subprocess
import tempfile


class Claude:
    def __init__(self, model='claude-opus-5-5', timeout_s=240):
        base = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Claude-Data')
        found = glob.glob(os.path.join(base, '*', 'claude-code', '*', '*', 'claude.exe'))
        self.exe = os.environ.get('RAIL_CLAUDE_CLI') or shutil.which('claude') or (max(found, key=os.path.getmtime) if found else None)
        self.model, self.timeout_s = model, timeout_s
        self.cwd = tempfile.mkdtemp(prefix='guard_ai_')                  # an empty folder: no project files in context

    def complete(self, system, user, schema):
        if not self.exe:
            raise RuntimeError('Claude Code is not installed here')
        r = subprocess.run([self.exe, '-p', '--output-format', 'json', '--tools', '', '--model', self.model, '--no-session-persistence',
                            '--strict-mcp-config', '--json-schema', json.dumps(schema), '--system-prompt', system],
                           input=user, capture_output=True, text=True, encoding='utf-8', cwd=self.cwd, timeout=self.timeout_s)
        j = json.loads(r.stdout)
        if j.get('is_error') or not j.get('structured_output'):
            raise RuntimeError(str(j.get('result'))[:200])
        return j['structured_output'], dict(usd=j.get('total_cost_usd') or 0.0)       # what this call would cost at API list price
