import importlib.util
import gzip
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

SPEC = importlib.util.spec_from_file_location('validate_archive_media', Path(__file__).parents[1] / 'validate_archive_media.py')
media = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(media)


def box(kind, payload):
    return struct.pack('>I4s', len(payload) + 8, kind.encode()) + payload


def rgb_png(pixels):
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload))
    header = struct.pack('>IIBBBBB', 2, 1, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) +
            chunk(b'IDAT', zlib.compress(b'\0' + pixels)) + chunk(b'IEND', b''))


def movie(nal_size=2, chunk_offset=None):
    full = b'\0' * 4
    ftyp = box('ftyp', b'isom\0\0\0\0isomavc1')
    sample = struct.pack('>I', nal_size) + b'\x65\x88'
    mdat = box('mdat', sample * 4)
    visual = bytearray(78)
    struct.pack_into('>HH', visual, 24, 640, 480)
    avcc = box('avcC', b'\x01\x64\x00\x1f\xff\xe0\x00')
    stsd = box('stsd', full + struct.pack('>I', 1) + box('avc1', visual + avcc))
    stts = box('stts', full + struct.pack('>III', 1, 4, 100))
    stsz = box('stsz', full + struct.pack('>II', 0, 4) + struct.pack('>IIII', *([len(sample)] * 4)))
    stsc = box('stsc', full + struct.pack('>IIII', 1, 1, 4, 1))
    stco = box('stco', full + struct.pack('>II', 1, len(ftyp) + 8 if chunk_offset is None else chunk_offset))
    stbl = box('stbl', stsd + stts + stsz + stsc + stco)
    mdhd = box('mdhd', full + struct.pack('>IIII', 0, 0, 1000, 400) + b'\0' * 4)
    hdlr = box('hdlr', full + b'\0' * 4 + b'vide' + b'\0' * 12)
    return ftyp + mdat + box('moov', box('trak', box('mdia', mdhd + hdlr + box('minf', stbl))))


class MediaValidationTest(unittest.TestCase):
    def test_mixed_phone_inference_formats_and_frame_pairing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []

            def add(kind, name, data, metadata):
                relative = f'artifacts/{kind}/{name}'
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                entry = {'path': relative, 'type': kind, 'size': len(data),
                         'sha256': hashlib.sha256(data).hexdigest(), 'metadata': metadata}
                files.append(entry)
                return entry

            image = bytes((255, 8, 11, 31, 82, 128))
            old_jpeg = b'\xff\xd8\xff\xc0\x00\x11\x08\x00\x01\x00\x02\x03' + b'\0' * 9 + b'\xff\xd9'
            for filename, encoded in [('new.png', rgb_png(image)), ('old.jpg', old_jpeg)]:
                identity = {'inference_id': filename, 'camera_source': 'phone',
                            'camera_frame_number': 77, 'capture_elapsed_ns': 2_001_234_567}
                raster = {**identity, 'width': 2, 'height': 1, 'fx_px': 200., 'fy_px': 203.,
                          'cx_px': 1., 'cy_px': .5}
                add('inference_rgb', filename, encoded, raster)
                add('phone_metric_depth', filename + '.gz', gzip.compress(struct.pack('<ff', 0.67, 3.1)), raster)
                add('semantic_labels', filename + '.bin', b'\1\2', identity.copy())
                result = add('semantic_confidence', filename + '.bin', struct.pack('<ff', .5, .75), identity.copy())
                if filename == 'new.png':
                    new_confidence = result

            def validate():
                (root / 'manifest.json').write_text(json.dumps({
                    'files': files, 'state': 'completed', 'session_id': 'test-phone-formats',
                }), encoding='utf-8')
                return media.validate(root)

            report = validate()
            self.assertEqual([], report['media_errors'])
            self.assertEqual({'jpeg': 1, 'png': 1}, report['aggregate']['rgb_formats'])
            self.assertEqual(2, report['aggregate']['phone_input_pairs'])
            self.assertEqual(2, report['aggregate']['phone_metric_depth_frames'])
            for pair in report['inference_pairing']:
                self.assertTrue(pair['phone_frame_identity_identical'])
                self.assertTrue(pair['phone_intrinsics_match'])
                self.assertTrue(pair['phone_input_dimensions_match'])
                self.assertTrue(pair['semantic_result_present'])
            new_confidence['metadata']['camera_frame_number'] += 1
            self.assertIn('phone_frame_identity_identical', validate()['media_errors'][0]['error'])

    def test_png_chunk_crc_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'frame.png'
            image = bytearray(rgb_png(bytes(6)))
            image[20] ^= 1
            path.write_bytes(image)
            with self.assertRaisesRegex(media.MediaError, 'CRC'):
                media.inference_image_info(path)

    def test_real_sample_tables_and_capture_index_are_compared(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'clip.mp4'
            path.write_bytes(movie())
            frames = [{'frame_number': i * 2, 'capture_elapsed_ns': 1000000000 + i * 100000000, 'pts_us': i * 100000} for i in range(4)]
            result = media.video_info(path, {'start_elapsed_ns': 1000000000, 'frames': frames})
            self.assertEqual((640, 480), (result['width'], result['height']))
            self.assertEqual(4, result['sample_count'])
            self.assertEqual(10, result['average_fps'])
            self.assertTrue(result['index_count_matches_samples'])
            self.assertEqual(0, result['mp4_pts_index_max_error_us'])
            self.assertFalse(result['decoded_frames_verified'])

    def test_corrupt_nal_length_and_out_of_mdat_offset_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'clip.mp4'
            for data in [movie(nal_size=200), movie(chunk_offset=0)]:
                path.write_bytes(data)
                with self.assertRaises(media.MediaError):
                    media.video_info(path)

    def test_truncated_box_and_jpeg_are_rejected(self):
        with self.assertRaises(media.MediaError):
            media.boxes(struct.pack('>I4s', 100, b'moov'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'image.jpg'
            path.write_bytes(b'\xff\xd8\xff\xc0\x00\x11\x08\x01\xe0\x02\x80\x03' + b'\0' * 9 + b'\xff\xd9')
            self.assertEqual(640, media.jpeg_info(path)['width'])
            path.write_bytes(b'\xff\xd8broken')
            with self.assertRaises(media.MediaError):
                media.jpeg_info(path)


if __name__ == '__main__':
    unittest.main()
