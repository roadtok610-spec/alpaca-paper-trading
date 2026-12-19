#!/usr/bin/env python3
"""Tests for issue #225 — reusable failure-to-Slack notifier job.

Acceptance: a reusable notify-on-failure job posting repo/workflow/
run URL to Slack #ops via a webhook secret (never committed), a
documented snippet so each workflow can include it in a few lines,
and no workflow enabled until Actions setup is approved post-Dec 21
— so the notifier is workflow_call-only and no caller references it
yet. Adopted design pins (Pipeline 7824854619, amended 7825821146;
Data QC): cancelled runs notify with a 'cancelled (manual or
timeout)' label, multi-job result is failure-wins, empty secret
fails closed with zero POST attempts and the URL never printed, and
exactly one POST attempt (no retries).

Offline: reads the workflow file as text and execs its inline payload
script with urlopen stubbed; no network, no orders.
"""
import contextlib
import io
import json
import os
import re
import sys
import textwrap
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW_DIR = os.path.join(ROOT, '.github', 'workflows')
WORKFLOW = os.path.join(WORKFLOW_DIR, 'notify-failure.yml')


def _inline_python(text):
    """The python heredoc inside the run: block, dedented."""
    lines = text.splitlines()
    start = next(i for i, l in enumerate(lines) if "<<'PY'" in l)
    end = next(i for i in range(start + 1, len(lines))
               if lines[i].strip() == 'PY')
    return textwrap.dedent('\n'.join(lines[start + 1:end]))


class TestNotifierWorkflowShape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW) as f:
            cls.text = f.read()

    def test_reusable_only_not_enabled(self):
        # workflow_call is the only trigger: no push/release/dispatch
        # can run it standalone, and no caller wires it in yet.
        self.assertRegex(self.text, r'(?m)^\s+workflow_call:\s*$')
        for trigger in ('push:', 'release:', 'workflow_dispatch:',
                        'schedule:', 'pull_request:'):
            self.assertNotRegex(
                self.text, r'(?m)^\s+%s\s*$' % re.escape(trigger),
                f'{trigger} would enable the notifier standalone')
        for name in os.listdir(WORKFLOW_DIR):
            if name == 'notify-failure.yml':
                continue
            with open(os.path.join(WORKFLOW_DIR, name)) as f:
                self.assertNotIn(
                    'notify-failure.yml', f.read(),
                    f'{name} already calls the notifier; wiring waits '
                    'for post-Dec-21 approval + the webhook secret')

    def test_webhook_comes_from_secret_never_committed(self):
        self.assertNotIn('hooks.slack.com', self.text)
        self.assertRegex(
            self.text,
            r'(?m)^\s+SLACK_WEBHOOK_URL:\s*'
            r'\$\{\{\s*secrets\.SLACK_WEBHOOK_URL\s*\}\}\s*$')

    def test_no_expression_interpolation_inside_run_block(self):
        in_block, run_indent = False, 0
        for line in self.text.splitlines():
            m = re.match(r'^(\s*)run:\s*\|\s*$', line)
            if m:
                in_block, run_indent = True, len(m.group(1))
                continue
            if in_block:
                if line.strip() and \
                        len(line) - len(line.lstrip()) <= run_indent:
                    in_block = False
                else:
                    self.assertNotIn('${{', line,
                                     f'interpolated in run: {line}')

    def test_job_is_bounded_and_permissionless(self):
        m = re.search(r'(?m)^\s+timeout-minutes:\s*(\d+)\s*$', self.text)
        self.assertIsNotNone(m, 'no timeout-minutes on the notify job')
        self.assertEqual(int(m.group(1)), 2)  # design pin
        self.assertRegex(self.text, r'(?m)^permissions:\s*\{\}\s*$')

    def test_caller_snippet_documented(self):
        # The few-lines include each future workflow copies: needs +
        # always() && (failure || cancelled) + uses + result/ref/sha
        # inputs + the explicit secret pass-through (never inherit).
        for needle in (
                'needs:',
                "if: always() && (needs.test.result == 'failure' || "
                "needs.test.result == 'cancelled')",
                "if: always() && (contains(needs.*.result, 'failure') "
                "|| contains(needs.*.result, 'cancelled'))",
                "result: ${{ contains(needs.*.result, 'failure') && "
                "'failure' || 'cancelled' }}",
                'uses: ./.github/workflows/notify-failure.yml',
                'workflow_name: ${{ github.workflow }}',
                'ref: ${{ github.ref }}',
                'sha: ${{ github.sha }}',
                'secrets.SLACK_WEBHOOK_URL'):
            self.assertIn(needle, self.text)
        self.assertNotIn('secrets: inherit', self.text.replace(
            'never secrets: inherit', ''))

    def test_inputs_and_secret_declaration(self):
        for name in ('result', 'workflow_name', 'run_url', 'ref',
                     'sha'):
            self.assertRegex(self.text, r'(?m)^      %s:\s*$' % name)
        # required: false on the secret lets the empty check emit our
        # ::error:: line instead of a generic workflow-call failure.
        secret_block = self.text.split('\n    secrets:\n', 1)[1]
        self.assertIn('required: false', secret_block)
        self.assertNotIn('required: true', secret_block)


class TestNotifierPayload(unittest.TestCase):
    """Exec the workflow's inline script with urlopen stubbed."""

    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW) as f:
            cls.script = _inline_python(f.read())

    def _run(self, env, fail_post=False):
        captured = {'attempts': 0}

        def fake_urlopen(request, timeout=None):
            captured['attempts'] += 1
            captured['url'] = request.full_url
            captured['body'] = json.loads(request.data.decode())
            captured['timeout'] = timeout
            if fail_post:
                raise OSError('simulated POST failure')

            class Resp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            return Resp()

        fake_urllib = types.ModuleType('urllib')
        fake_request = types.ModuleType('urllib.request')
        fake_request.Request = __import__(
            'urllib.request', fromlist=['Request']).Request
        fake_request.urlopen = fake_urlopen
        fake_urllib.request = fake_request
        out, err = io.StringIO(), io.StringIO()
        captured['stdout'], captured['stderr'] = out, err
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.dict(sys.modules,
                                {'urllib': fake_urllib,
                                 'urllib.request': fake_request}), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                exec(compile(self.script, 'notify-failure-inline',
                             'exec'), {'__name__': '__main__'})
            except (SystemExit, OSError) as e:
                captured['exception'] = e
        return captured

    def _env(self, **over):
        env = {
            'SLACK_WEBHOOK_URL': 'https://example.invalid/hook',
            'RESULT': 'failure',
            'REPO': 'roadtok610-spec/alpaca-paper-trading',
            'WORKFLOW_NAME': 'Release tests',
            'RUN_URL': 'https://github.com/roadtok610-spec/'
                       'alpaca-paper-trading/actions/runs/123',
            'REF': 'refs/heads/main',
            'SHA': 'b5a5ac88ebfbae37f992f3cf42a0dff24d07f005',
        }
        env.update(over)
        return env

    def test_posts_repo_workflow_and_run_url(self):
        captured = self._run(self._env())
        self.assertEqual(captured['url'], 'https://example.invalid/hook')
        self.assertEqual(captured['attempts'], 1)
        text = captured['body']['text']
        self.assertIn(':x: Workflow failed', text)
        self.assertIn('roadtok610-spec/alpaca-paper-trading', text)
        self.assertIn('Release tests', text)
        self.assertIn('refs/heads/main @ b5a5ac8', text)
        self.assertIn('/actions/runs/123', text)
        self.assertIsNotNone(captured['timeout'])
        # Webhook URL never printed on the success path.
        self.assertNotIn('example.invalid',
                         captured['stdout'].getvalue()
                         + captured['stderr'].getvalue())

    def test_cancelled_label(self):
        captured = self._run(self._env(RESULT='cancelled'))
        text = captured['body']['text']
        self.assertIn(':warning: Workflow cancelled '
                      '(manual or timeout)', text)
        self.assertNotIn('Workflow failed', text)

    def test_failure_wins_both_jobs_fixture(self):
        # Design proof 3: one failed + one cancelled job -> the
        # documented caller expression yields 'failure', and that
        # result posts the failure label. Cancelled-only yields
        # 'cancelled'. (Expression text pinned in the shape tests.)
        def caller_result(results):
            return 'failure' if 'failure' in results else 'cancelled'

        self.assertEqual(
            caller_result(['failure', 'cancelled']), 'failure')
        self.assertEqual(caller_result(['cancelled']), 'cancelled')
        captured = self._run(self._env(
            RESULT=caller_result(['cancelled', 'failure'])))
        self.assertIn('Workflow failed', captured['body']['text'])

    def test_missing_webhook_fails_closed_zero_posts(self):
        for env in ({k: v for k, v in self._env().items()
                     if k != 'SLACK_WEBHOOK_URL'},
                    self._env(SLACK_WEBHOOK_URL='')):
            captured = self._run(env)
            exc = captured.get('exception')
            self.assertIsInstance(exc, SystemExit)
            self.assertEqual(exc.code, 1)
            # Fail-closed: zero POST attempts, exact ::error:: line,
            # and no webhook URL in stdout/stderr.
            self.assertEqual(captured['attempts'], 0)
            output = (captured['stdout'].getvalue()
                      + captured['stderr'].getvalue())
            self.assertIn('::error::SLACK_WEBHOOK_URL secret is '
                          'empty — failure notification NOT sent',
                          output)
            self.assertNotIn('example.invalid', output)

    def test_post_failure_exactly_one_attempt_no_retry(self):
        captured = self._run(self._env(), fail_post=True)
        self.assertIsInstance(captured.get('exception'), OSError)
        self.assertEqual(captured['attempts'], 1)
        output = (captured['stdout'].getvalue()
                  + captured['stderr'].getvalue())
        self.assertNotIn('example.invalid', output)


if __name__ == '__main__':
    unittest.main()
