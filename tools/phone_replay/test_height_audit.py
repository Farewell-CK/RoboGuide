"""Synthetic fixtures are height codes, not estimates of real obstacle recall."""
import unittest
import numpy as np
from height_audit import variants, reachable, inflate, center_gradient
from trace_grid import filtered


def profiles():
    # 5 codes per 20 cm voxel. Obstacles are deliberately narrow in XY.
    floor = np.full((80,80),65,np.int16)
    post = floor.copy()
    post[40,40] += 25
    rail = floor.copy()
    rail[40,37:44] += 15
    up = floor.copy()
    up[40:,:] += 15
    drop = floor.copy()
    drop[40:,:] -= 15
    steps = floor.copy()
    for i in range(4):
        steps[40+i:,:] += 5
    box = floor.copy()
    box[40:42,40:42] += 10
    return dict(flat=floor, single_voxel_post=post, narrow_rail=rail, raised=up,
                drop=drop, stairs=steps, low_box=box)


class HeightTests(unittest.TestCase):
    def test_original_and_inflation(self):
        rng = np.random.default_rng(937)
        raw = rng.choice([-1,0,30,50,70,95,100],(80,80))
        h = rng.integers(-1,101,size=(80,80),dtype=np.int16)
        med,edge,base,plan = filtered(raw,h)
        np.testing.assert_array_equal(variants(h)['original'],edge)
        np.testing.assert_array_equal(inflate(base),plan)

    def test_no_corner_cut_or_crossing(self):
        grid = np.zeros((80,80),int)
        grid[39:42,39:42]=100
        grid[40,40]=grid[39,39]=0
        self.assertFalse(reachable(grid))
        grid[39,40]=0
        self.assertTrue(reachable(grid))

    def test_conservative_rule_keeps_reference_edges_in_fixtures(self):
        for name, h in profiles().items():
            masks = variants(h)
            self.assertEqual(name in ('single_voxel_post','narrow_rail','raised','drop'),
                             masks['original'].any(),name)
            self.assertFalse((masks['original'] & ~masks['guarded']).any(),name)

    def test_source_threshold_misses_smaller_height_changes(self):
        # Each step spans one 20 cm cell. Even across two steps, Sobel peaks at 40.
        for name in ('stairs', 'low_box'):
            h = profiles()[name]
            self.assertGreater(int(np.ptp(h)), 0)
            self.assertFalse(variants(h)['original'].any())

    def test_median_can_erase_a_thin_object(self):
        masks = variants(profiles()['narrow_rail'])
        self.assertTrue(masks['original'].any())
        self.assertFalse(masks['median'].any())

    def test_both_sides_of_937(self):
        h = np.full((80,80),73,np.int16)
        h[38:41,38]=[88,88,93]
        self.assertEqual(center_gradient(h),65)
        self.assertTrue(variants(h)['original'][39,39])
        h[38:41,38:41]=[[73,73,78],[73,73,78],[73,73,73]]
        self.assertEqual(center_gradient(h),15)
        self.assertFalse(variants(h)['original'][39,39])


if __name__ == '__main__':
    unittest.main()
