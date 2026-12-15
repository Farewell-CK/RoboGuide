import unittest
import numpy as np

from depth_limit import before_boost, limit_boost


class DepthLimitTest(unittest.TestCase):
    def setUp(self):
        self.z = np.full((336, 448), 1.5, np.float32)
        self.labels = np.full(self.z.shape, 15, np.uint8)
        self.confidence = np.full(self.z.shape, 220, np.uint8)
        self.frame = dict(pose=np.diag([1, -1, -1, 1]), fx=268, fy=268, cx=223.5, cy=111.5)

    def run_case(self):
        return limit_boost(self.z, self.labels, self.confidence, self.frame, camera_height_m=1.10)

    def test_breakpoints(self):
        z = np.array([.65, 1.2, 1.8, 6.72, 9.42], np.float32)
        np.testing.assert_allclose(before_boost(z), [.65, 1.2, 1.6, 4, 6], atol=1e-6)

    def test_reduce_only_extra_distance(self):
        self.z[:100] = np.linspace(0, 10, 448, dtype=np.float32)
        self.z[0, :4] = [.65, 1.2, 1.200001, np.nan]
        result, h = self.run_case()
        self.assertEqual(h, 1.5)
        self.assertTrue(np.isnan(result[0, 3]))
        self.assertLess(result[-1, -1], self.z[-1, -1])
        valid = np.isfinite(self.z)
        self.assertTrue((result[valid] <= self.z[valid]).all())
        self.assertTrue((result[valid] >= before_boost(self.z[valid])).all())
        for threshold in (.65, 1.2):
            np.testing.assert_array_equal(result <= threshold, self.z <= threshold)
        np.testing.assert_array_equal(result[self.z <= 1.2], self.z[self.z <= 1.2])

    def test_fallbacks(self):
        self.frame['pose'] = None
        self.assertIs(self.run_case()[0], self.z)
        self.frame['pose'] = np.eye(4)
        self.assertIsNone(self.run_case()[1])
        self.frame['pose'] = np.diag([1, -1, -1, 1])
        self.confidence.fill(152)
        self.assertIsNone(self.run_case()[1])
        self.confidence.fill(255)
        self.z[:, :224] = .55
        self.assertIsNone(self.run_case()[1])
        self.z.fill(1.)
        self.assertIs(self.run_case()[0], self.z)
        self.labels.fill(6)
        self.assertIsNone(self.run_case()[1])


if __name__ == '__main__':
    unittest.main()
