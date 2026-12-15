import unittest
import numpy as np

from temporal_audit import History, RULES, evidence


class CounterTest(unittest.TestCase):
    def setUp(self):
        self.pose = np.eye(4)
        self.k = [95., 95., 60., 60.]
        self.far = np.full((121,121), 2., np.float32)
        self.leaf = np.array([[.1,.1,1.1,.8,0,0,0,.9]])
        self.track = History()

    def run_at(self,t,z=None,gen=1):
        flags, _ = self.track.update(self.leaf,self.far if z is None else z,
                                     self.pose, self.k, t,gen)
        return {r for r, flag in zip(RULES, flags[0]) if flag}

    def test_first_seen_and_counters(self):
        self.assertEqual(self.run_at(0),set())
        self.assertEqual(self.run_at(1),{'box1','center1'})
        self.assertEqual(self.run_at(2),{'box1','box2','center1','center2'})
        self.assertIn('box3',self.run_at(3))
        self.pose[0,3] = .12
        self.assertIn('moving2',self.run_at(4))

    def test_reappearance_even_at_one_pixel_resets_immediately(self):
        for t in range(3):
            self.run_at(t)
        z = self.far.copy()
        z[63,63] = 1.1
        self.assertFalse(self.run_at(3,z))
        self.assertNotIn('box2',self.run_at(4))

    def test_sudden_new_near_obstacle_is_not_cleared(self):
        for t in range(3):
            self.run_at(t)
        extra = self.leaf.copy()
        extra[0,2] = .50
        z = self.far.copy()
        z[60:95,79] = .5
        flags,hit = self.track.update(np.vstack((self.leaf,extra)),z,
                                      self.pose,self.k,3,1)
        self.assertTrue(hit[1])
        self.assertFalse(flags[1].any())
        self.assertFalse(flags[0,RULES.index('box2')])

    def test_no_counting_a_second_projection(self):
        self.run_at(1)
        with self.assertRaises(ValueError):
            self.run_at(1)

    def test_gap_generation_and_occ_increase(self):
        for t in range(3):
            self.run_at(t)
        self.assertFalse(self.run_at(3,gen=2))
        self.assertFalse(self.run_at(12,gen=2))
        self.run_at(13,gen=2)
        self.leaf[0,3]=.95
        self.assertFalse(self.run_at(14,gen=2))

    def test_box_checks_occlusion_and_missing_depth(self):
        for value in [0.,np.nan,np.inf,15.,.45,1.3]:
            z=self.far.copy()
            z[63,63]=value
            center,full=evidence(self.leaf[:,:3],self.pose,self.k,z)
            self.assertTrue(center[0])
            self.assertFalse(full[0])

    def test_outside_and_behind_camera(self):
        for xyz in ([-.7,.1,1.1],[.1,.1,-1.],[.1,.1,3.5]):
            _,full=evidence(np.array([xyz]),self.pose,self.k,self.far)
            self.assertFalse(full.any())


if __name__=='__main__':
    unittest.main()
