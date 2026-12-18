import unittest
import numpy as np
from PIL import Image
from person_frame import suppress_people, person_mask


class PersonFrameTest(unittest.TestCase):
    def test_geometry_mask_can_represent_a_crowd_without_fabricating_background(self):
        mask = person_mask(np.full((80, 60), 12), np.ones((80, 60)), {12: 'person'})
        self.assertTrue(mask.all())
    def test_visible_background_is_preserved(self):
        pixels = np.full((80, 120, 3), 150, dtype='uint8')
        pixels[25:55, 50:65] = [230, 10, 10]
        labels = np.zeros((80, 120), dtype=int)
        labels[25:55, 50:65] = 12
        result, ratio = suppress_people(Image.fromarray(pixels), labels, np.ones_like(labels), {0: 'wall', 12: 'person'})
        output = np.array(result)
        self.assertGreater(ratio, .04)
        np.testing.assert_array_equal(output[:20], pixels[:20])
        self.assertGreater(output[40, 57, 1], 100)

    def test_no_people_does_not_change_pixels(self):
        pixels = np.arange(60 * 80 * 3, dtype='uint8').reshape(60, 80, 3)
        result, ratio = suppress_people(Image.fromarray(pixels), np.zeros((60, 80)), np.ones((60, 80)), {0: 'wall', 12: 'person'})
        self.assertEqual(0, ratio)
        np.testing.assert_array_equal(pixels, np.array(result))

    def test_crowd_cannot_turn_into_a_fabricated_match(self):
        with self.assertRaisesRegex(ValueError, '遮挡过多'):
            suppress_people(Image.new('RGB', (60, 80)), np.full((80, 60), 12), np.ones((80, 60)), {12: 'person'})

    def test_unknown_label_mapping_is_not_silently_raw(self):
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            suppress_people(Image.new('RGB', (60, 80)), np.zeros((80, 60)), np.ones((80, 60)), {0: 'wall'})

    def test_low_confidence_label_is_not_erased(self):
        result, ratio = suppress_people(Image.new('RGB', (60, 80)), np.full((80, 60), 12), np.full((80, 60), .1), {12: 'person'})
        self.assertEqual(0, ratio)


if __name__ == '__main__':
    unittest.main()
