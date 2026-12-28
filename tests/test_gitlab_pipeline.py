"""GitLab.set_body against a fake GitLab API: when does it start a new MR pipeline?"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.dont_write_bytecode = True
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pr-visual")
_loader = importlib.machinery.SourceFileLoader("pr_visual", SCRIPT)
pv = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_visual", _loader))
_loader.exec_module(pv)

MR = "/projects/group%2Frepo/merge_requests/7"
PROJECT, FORK = 50, 51
CHECK, TEST = "pr-visual-check", "test"


def pipeline(pid, source="merge_request_event", project=PROJECT):
    return {"id": pid, "source": source, "project_id": project}


class FakeGitLab(BaseHTTPRequestHandler):
    def _answer(self):
        s, url = self.server, urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        s.seen.append((self.command, url.path, body))
        status, data = s.fail.get((self.command, url.path), 200), {}
        if self.headers.get("PRIVATE-TOKEN") != "fake":
            status = 401
        if status == 200:
            if (self.command, url.path) == ("GET", MR + "/pipelines"):
                data = s.pipelines[:int(q.get("per_page", 20))]
            elif (self.command, url.path) == ("POST", MR + "/pipelines"):
                data = {"id": 999}
            elif self.command == "GET" and url.path in s.jobs:
                n, page = int(q.get("per_page", 20)), int(q.get("page", 1))
                data = [{"name": x} for x in s.jobs[url.path][(page - 1) * n:page * n]]
            elif (self.command, url.path) != ("PUT", MR):
                status = 404
        out = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = _answer

    def log_message(self, *a):
        pass


class SetBodyPipeline(unittest.TestCase):
    def setUp(self):
        self.srv = HTTPServer(("127.0.0.1", 0), FakeGitLab)
        self.srv.seen, self.srv.fail, self.srv.pipelines, self.srv.jobs = [], {}, [], {}
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        for p in (mock.patch.object(pv, "GL_API", f"http://127.0.0.1:{self.srv.server_port}"),
                  mock.patch.dict(os.environ, {"GITLAB_TOKEN": "fake"})):
            p.start()
            self.addCleanup(p.stop)

    def jobs(self, pid, names, project=PROJECT):
        self.srv.jobs[f"/projects/{project}/pipelines/{pid}/jobs"] = names

    def set_body(self):
        """Run set_body; return (number of pipeline starts, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            pv.GitLab("group/repo", 7).set_body("new text")
        method, path, body = self.srv.seen[0]
        self.assertEqual((method, path, json.loads(body)), ("PUT", MR, {"description": "new text"}))
        return self.starts(), out.getvalue(), err.getvalue()

    def starts(self):
        return sum(1 for m, p, _ in self.srv.seen if (m, p) == ("POST", MR + "/pipelines"))

    def assert_started(self):
        n, out, err = self.set_body()
        self.assertEqual((n, err), (1, ""))
        self.assertIn("started MR pipeline 999", out)

    def assert_no_job(self, pid):
        n, out, err = self.set_body()
        self.assertEqual((n, err), (0, ""))
        self.assertIn(f"no {CHECK} job in MR pipeline {pid}; no new pipeline started", out)

    def assert_no_pipeline_yet(self):
        n, out, err = self.set_body()
        self.assertEqual((n, err), (0, ""))
        self.assertIn("no MR pipeline yet", out)

    def test_check_job_starts_one(self):
        self.srv.pipelines = [pipeline(10)]
        self.jobs(10, [TEST, CHECK])
        self.assert_started()

    def test_no_check_job_starts_none(self):
        self.srv.pipelines = [pipeline(10)]
        self.jobs(10, [CHECK + "-lint", TEST])
        self.assert_no_job(10)

    def test_no_pipeline_starts_none(self):
        self.assert_no_pipeline_yet()

    def test_only_a_push_pipeline_starts_none(self):
        self.srv.pipelines = [pipeline(10, "push")]
        self.jobs(10, [CHECK])
        self.assert_no_pipeline_yet()

    def test_newer_push_pipeline_is_ignored(self):
        self.srv.pipelines = [pipeline(i, "push") for i in range(40, 10, -1)] + [pipeline(10)]
        self.jobs(40, [TEST])
        self.jobs(10, [CHECK])
        self.assert_started()

    def test_newest_mr_pipeline_decides_in_any_list_order(self):
        self.srv.pipelines = [pipeline(10), pipeline(12), pipeline(11)]
        self.jobs(10, [CHECK])
        self.jobs(11, [CHECK])
        self.jobs(12, [TEST])
        self.assert_no_job(12)

    def test_check_job_on_the_second_page(self):
        self.srv.pipelines = [pipeline(10)]
        self.jobs(10, [f"t{i}" for i in range(100)] + [CHECK])
        self.assert_started()

    def test_exactly_one_full_page_without_the_job(self):
        self.srv.pipelines = [pipeline(10)]
        self.jobs(10, [f"t{i}" for i in range(100)])
        self.assert_no_job(10)

    def test_fork_mr_reads_the_jobs_of_the_fork(self):
        self.srv.pipelines = [pipeline(10, project=FORK)]
        self.jobs(10, [CHECK], project=FORK)
        self.assert_started()

    def test_unreadable_pipeline_list_warns(self):
        self.srv.fail[("GET", MR + "/pipelines")] = 500
        n, out, err = self.set_body()
        self.assertEqual((n, out), (0, ""))
        self.assertIn("could not read the MR pipelines", err)

    def test_unreadable_job_list_warns(self):
        self.srv.pipelines = [pipeline(10)]
        self.srv.fail[("GET", f"/projects/{PROJECT}/pipelines/10/jobs")] = 500
        n, out, err = self.set_body()
        self.assertEqual((n, out), (0, ""))
        self.assertIn("could not read the MR pipelines", err)

    def test_refused_start_warns(self):
        self.srv.pipelines = [pipeline(10)]
        self.jobs(10, [CHECK])
        self.srv.fail[("POST", MR + "/pipelines")] = 405
        n, out, err = self.set_body()
        self.assertEqual((n, out), (1, ""))
        self.assertIn("could not start a new MR pipeline", err)

    def test_failed_description_update_stops(self):
        self.srv.pipelines = [pipeline(10)]
        self.jobs(10, [CHECK])
        self.srv.fail[("PUT", MR)] = 500
        with self.assertRaises(urllib.error.HTTPError) as cm:
            pv.GitLab("group/repo", 7).set_body("new text")
        cm.exception.close()
        self.assertEqual(len(self.srv.seen), 1)


if __name__ == "__main__":
    unittest.main()
