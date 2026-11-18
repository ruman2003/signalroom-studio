from datetime import UTC, datetime, timedelta
import unittest

from studio.learning import due_metric_window, promote, propose, rollback, select_policy, start_canary


def observations(prefix=""):
    rows = []
    for split in ("holdout", "evaluation"):
        for creator in range(6):
            for policy in ("v1", "v2"):
                for n in range(3):
                    event = f"{prefix}:{split}:{creator}:{policy}:{n}"
                    rows.append(
                        dict(
                            event_id=event,
                            creator=f"{split}{creator}",
                            account_id="owned",
                            platform="youtube",
                            game="fixture",
                            language="en",
                            story_type="drive",
                            age_hours=24.2,
                            duration_ms=17800,
                            period="evening",
                            policy=policy,
                            metric="views",
                            value=20 if policy == "v1" else 30,
                            split=split,
                            hard_qc_passed=True,
                        )
                    )
    return rows


def report(rows):
    return propose(rows, champion="v1", challenger="v2", metric="views")


class LearningTests(unittest.TestCase):
    def test_sparse_or_missing_values(self):
        self.assertEqual(report(observations()[:5])["decision"], "HOLD")
        rows = observations()
        for r in rows:
            if r["policy"] == "v2":
                r["value"] = None
        self.assertEqual(report(rows)["decision"], "HOLD")

    def test_disjoint_and_distinct_events(self):
        rows = observations()
        with self.assertRaises(ValueError):
            report(rows + [rows[0]])
        rows[0]["creator"] = "evaluation0"
        with self.assertRaises(ValueError):
            report(rows)

    def test_hard_failure_blocks_improved_metrics(self):
        rows = observations()
        rows[0]["hard_qc_passed"] = False
        self.assertEqual(report(rows)["decision"], "HOLD")

    def test_canary_rollout_and_rollback(self):
        result = report(observations())
        self.assertEqual(result["holdout"]["median_ci95"], [0.5, 0.5])
        rollout = start_canary(result, "owner1")
        assigned = [select_policy(rollout, str(i)) for i in range(1000)]
        self.assertGreater(assigned.count("v2"), 40)
        self.assertLess(assigned.count("v2"), 180)
        self.assertEqual(assigned[2], select_policy(rollout, "2"))
        with self.assertRaises(ValueError):
            promote(rollout, result, "owner1")
        upgraded = promote(rollout, report(observations("fresh")), "owner1")
        self.assertEqual(select_policy(upgraded, "any"), "v2")
        reverted = rollback(upgraded, "owner1", "quality regression")
        self.assertEqual(select_policy(reverted, "any"), "v1")
        self.assertEqual(len(reverted["history"]), 3)

    def test_owner_and_evidence_required(self):
        result = report(observations())
        with self.assertRaises(ValueError):
            start_canary(result, "")
        result["events"] -= 1
        with self.assertRaises(ValueError):
            start_canary(result, "owner")

    def test_delayed_poll_no_backfill(self):
        posted = datetime.now(UTC)
        self.assertIsNone(due_metric_window(posted, posted))
        self.assertEqual(due_metric_window(posted, posted + timedelta(hours=25)), 24)
        self.assertIsNone(due_metric_window(posted, posted + timedelta(hours=26), [24]))
        self.assertIsNone(due_metric_window(posted, posted + timedelta(hours=9), [6]))
