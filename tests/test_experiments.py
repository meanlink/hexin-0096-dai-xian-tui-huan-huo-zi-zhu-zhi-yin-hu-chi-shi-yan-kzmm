from domain.seed import LAYER, TRIAL
from tests import KioskCase


class ExperimentTests(KioskCase):
    def test_overlapping_traffic_and_time_cannot_publish(self):
        change = self.new_release(experiment="ANOTHER", previous=0, lower_bucket=1000, upper_bucket=9000)
        self.refuses("publish-slice", change, "layer_overlap")

    def test_same_traffic_slice_in_disjoint_time_is_allowed(self):
        start_from = self.now + 14 * 86400
        change = self.new_release(experiment="LATER", previous=0, start_at=start_from, end_before=start_from + 60)
        self.assertEqual(self.call("publish-slice", change)["state"], "live")

    def test_adjacent_half_open_ranges_can_coexist(self):
        first = self.call("publish-slice", self.new_release(upper_bucket=4000))
        second = self.new_release(layer_revision=first["layer_revision"], experiment="ALTERNATE",
                                  previous=0, lower_bucket=4000)
        self.assertEqual(self.call("publish-slice", second)["lower_bucket"], 4000)
        layers = self.call("traffic-map", {"layer": LAYER})
        active = [row for row in layers["experiments"] if row["state"] == "live"]
        self.assertEqual(len(active), 2)

    def test_publish_requires_layer_revision_to_prevent_stale_overlap_review(self):
        self.call("publish-slice", self.new_release())
        self.refuses("publish-slice", self.new_release(previous=2), "stale_layer")

    def test_releasing_next_experiment_revision_preserves_history(self):
        released = self.call("publish-slice", self.new_release())
        self.assertEqual(released["revision"], 2)
        traced = self.call("traffic-map", {"layer": LAYER})
        self.assertEqual([row["state"] for row in traced["experiments"]], ["superseded", "live"])

    def test_stopped_experiment_can_never_be_republished_under_same_reference(self):
        self.call("stop-experiment", {"experiment": TRIAL, "revision": 1})
        self.refuses("publish-slice", self.new_release(layer_revision=3), "experiment_retired")

    def test_stopping_an_entire_layer_rejects_even_new_experiments(self):
        self.call("stop-layer", {"layer": LAYER, "stop_ref": "SALE-STOP"})
        self.refuses("publish-slice", self.new_release(layer_revision=3, experiment="MORE-RET", previous=0),
                     "layer_stopped")

    def test_two_publishers_cannot_both_claim_same_release_epoch(self):
        from concurrent.futures import ThreadPoolExecutor
        from runtime.errors import BusinessError

        def publish(name):
            try:
                row = self.call("publish-slice", self.new_release(experiment=name, previous=0,
                                start_at=self.now + 15 * 86400, end_before=self.now + 15 * 86400 + 300))
            except BusinessError as error:
                return error.code
            return row["state"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(publish, ("FIRST-APP", "SECOND-APP")))
        self.assertCountEqual(outcomes, ["live", "stale_layer"])
