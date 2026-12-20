"""Unit tests for charts/delivery-exporter/files/exporter.py. Run: python3 -I -m unittest discover -s tests/exporter"""
import importlib.util
import os
import unittest

spec = importlib.util.spec_from_file_location("exporter", os.path.join(os.path.dirname(__file__), "..", "..", "charts", "delivery-exporter", "files", "exporter.py"))
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)

NOW = ex.ts("2026-12-19T12:00:00Z")


class FakeGitHub:
    def __init__(self, data):
        self.data = data

    def get(self, path, **params):
        return self.data[path]


def collector(data):
    m = ex.Metrics()
    return ex.Collector(FakeGitHub(data), "org", m, now=lambda: NOW), m


def series(m, name):
    return {k[1]: v for k, v in list(m.counters.items()) + list(m.gauges.items()) if k[0] == name}


class T(unittest.TestCase):
    def test_unmanaged_repos_are_counted(self):
        c, m = collector({"/orgs/org/repos": [{"name": "foundation-cluster"}, {"name": "scratch"}, {"name": "old-thing", "archived": True}, {"name": "release-erp-mock"}],
                          "/repos/org/foundation-cluster/pulls": [], "/repos/org/foundation-cluster/deployments": [],
                          "/repos/org/release-erp-mock/pulls": [], "/repos/org/release-erp-mock/deployments": []})
        c.poll()
        g = series(m, "control_repos")
        self.assertEqual(g[(("managed", "true"),)], 2)
        self.assertEqual(g[(("managed", "false"),)], 1)

    def test_merged_pr_lead_time_and_unreviewed_merge(self):
        c, m = collector({"/repos/org/r/pulls": [
            {"id": 1, "number": 1, "created_at": "2026-12-19T08:00:00Z", "merged_at": "2026-12-19T10:00:00Z"},
            {"id": 2, "number": 2, "created_at": "2026-12-19T08:00:00Z", "merged_at": None},
            {"id": 3, "number": 3, "created_at": "2026-12-19T09:00:00Z", "merged_at": "2026-12-19T09:30:00Z"}],
            "/repos/org/r/pulls/1/reviews": [{"state": "APPROVED"}], "/repos/org/r/pulls/3/reviews": [{"state": "COMMENTED"}]})
        c.pull_requests("r")
        h = m.hists[("delivery_pr_open_to_merge_seconds", (("repo", "r"),))]
        self.assertEqual(h["n"], 2)
        self.assertEqual(h["sum"], 7200 + 1800)
        self.assertEqual(series(m, "control_merged_prs_total")[(("repo", "r"),)], 2)
        self.assertEqual(series(m, "control_unreviewed_merges_total")[(("repo", "r"),)], 1)
        c.pull_requests("r")  # same PRs again: nothing is counted twice
        self.assertEqual(m.hists[("delivery_pr_open_to_merge_seconds", (("repo", "r"),))]["n"], 2)

    def test_old_prs_outside_the_lookback_are_ignored(self):
        c, m = collector({"/repos/org/r/pulls": [{"id": 1, "number": 1, "created_at": "2026-10-01T08:00:00Z", "merged_at": "2026-10-01T10:00:00Z"}]})
        c.pull_requests("r")
        self.assertEqual(m.hists, {})

    def test_deployments_failure_then_recovery_and_lead_time(self):
        data = {"/repos/org/r/deployments": [
            {"id": 10, "environment": "production", "sha": "a", "created_at": "2026-12-19T09:00:00Z"},
            {"id": 11, "environment": "production", "sha": "b", "created_at": "2026-12-19T10:00:00Z"},
            {"id": 12, "environment": "staging", "sha": "b", "created_at": "2026-12-19T09:30:00Z"},
            {"id": 13, "environment": "production", "sha": "c", "created_at": "2026-12-19T11:00:00Z"}],
            "/repos/org/r/deployments/10/statuses": [{"state": "failure", "created_at": "2026-12-19T09:05:00Z"}],
            "/repos/org/r/deployments/11/statuses": [{"state": "success", "created_at": "2026-12-19T10:10:00Z"}, {"state": "in_progress", "created_at": "2026-12-19T10:01:00Z"}],
            "/repos/org/r/deployments/12/statuses": [{"state": "success", "created_at": "2026-12-19T09:40:00Z"}],
            "/repos/org/r/deployments/13/statuses": [{"state": "in_progress", "created_at": "2026-12-19T11:01:00Z"}],
            "/repos/org/r/commits/b": {"commit": {"committer": {"date": "2026-12-19T09:50:00Z"}}}}
        c, m = collector(data)
        c.deployments("r")
        d = series(m, "delivery_deployments_total")
        self.assertEqual(d[(("environment", "production"), ("repo", "r"), ("state", "failure"))], 1)
        self.assertEqual(d[(("environment", "production"), ("repo", "r"), ("state", "success"))], 1)
        self.assertEqual(d[(("environment", "staging"), ("repo", "r"), ("state", "success"))], 1)
        self.assertEqual(m.hists[("delivery_recovery_seconds", (("repo", "r"),))]["sum"], ex.ts("2026-12-19T10:10:00Z") - ex.ts("2026-12-19T09:05:00Z"))
        self.assertEqual(m.hists[("delivery_merge_to_production_seconds", (("repo", "r"),))]["sum"], 1200)
        self.assertNotIn(13, c.seen_deployments)  # still in progress: looked at again next time

    def test_render_is_prometheus_text(self):
        m = ex.Metrics()
        m.inc("x_total", {"a": "b"})
        m.observe("h_seconds", 100, {"repo": "r"})
        text = m.render()
        self.assertIn('x_total{a="b"} 1', text)
        self.assertIn('h_seconds_bucket{repo="r",le="300"} 1', text)
        self.assertIn('h_seconds_bucket{repo="r",le="60"} 0', text)
        self.assertIn('h_seconds_count{repo="r"} 1', text)


if __name__ == "__main__":
    unittest.main()
