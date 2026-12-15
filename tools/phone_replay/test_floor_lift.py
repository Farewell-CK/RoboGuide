import unittest

import numpy as np

from floor_lift import interior, trials


class FloorLiftTest(unittest.TestCase):
    def setUp(self):
        self.z = np.full((336, 448), 1.6, dtype=np.float32)
        self.labels = np.full(self.z.shape, 15, dtype=np.uint8)
        self.conf = np.full(self.z.shape, 250, dtype=np.uint8)
        self.camera = dict(pose=np.diag([1, -1, -1, 1]), fx=268, fy=268, cx=223.5, cy=111.5)
        theta = .75
        c, s = np.cos(theta), np.sin(theta)
        self.camera['pose'] = np.array([[1, 0, 0, 0], [0, -c, s, 0],
                                        [0, -s, -c, 0], [0, 0, 0, 1]])
        self.z[:] = np.minimum(4., 1.1 / (c + s*(np.arange(336)[:, None] - 111.5)/268))
        self.points = [(i*2, 110+i*25, 152, 1.82, 1.5) for i in range(5)]

    def run_case(self, points=()):
        return trials(self.z, self.labels, self.conf, self.camera, points, height=1.5)

    def test_interior_border(self):
        a = np.ones((10, 10), bool)
        self.assertEqual(int(interior(a).sum()), 16)
        a[4, 4] = False
        self.assertFalse(interior(a).any())

    def test_no_pose_or_ground(self):
        self.labels.fill(6)
        for a in self.run_case(self.points).values():
            np.testing.assert_array_equal(a, self.z)
        self.labels.fill(15)
        self.camera['pose'] = None
        for a in self.run_case(self.points).values():
            np.testing.assert_array_equal(a, self.z)

    def test_holdout_tracks_never_used(self):
        odd = [(i+1, *p) for i, *p in self.points]
        a = self.run_case(odd)
        for k in ('local', 'scale'):
            np.testing.assert_array_equal(self.z, a[k])
        self.assertTrue(np.any(a['floor'] > self.z))

    def test_only_supported_regions(self):
        self.z[:30] = np.linspace(.1, 1.2, 30, dtype=np.float32)[:, None]
        a = self.run_case(self.points)
        for k in ('floor', 'local', 'scale'):
            self.assertTrue((a[k] > self.z).any(), k)
            self.assertTrue((a[k] >= self.z).all())
            self.assertLessEqual(float(np.max(a[k]-self.z)), .30001)
            np.testing.assert_array_equal(a[k][self.z <= 1.2], self.z[self.z <= 1.2])
        self.assertTrue((a['local'] <= a['floor']).all())
        np.testing.assert_array_equal(a['local'][:, 340:], self.z[:, 340:])
