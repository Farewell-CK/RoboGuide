"""Deterministic person suppression for place matching, using the existing semantic model."""
import base64
from io import BytesIO
import numpy as np
from PIL import Image, ImageFilter
from scipy.ndimage import distance_transform_edt, gaussian_filter

PROFILE = 'person-fill-v1'


def person_mask(labels, confidence, id2label):
    labels = np.asarray(labels)
    confidence = np.asarray(confidence)
    if labels.ndim != 2 or confidence.shape != labels.shape:
        raise ValueError('Invalid semantic mask')
    person_ids = [int(i) for i, name in id2label.items() if name.lower() == 'person']
    if not person_ids:
        raise ValueError('Person class unavailable')
    mask = np.isin(labels, person_ids) & (confidence >= .30)
    mask = np.array(Image.fromarray(mask.astype('uint8') * 255).filter(ImageFilter.MaxFilter(7))) > 0
    return mask


def suppress_people(image, labels, confidence, id2label):
    mask = person_mask(labels, confidence, id2label)
    ratio = float(mask.mean())
    if ratio > .45:
        raise ValueError('行人遮挡过多，请稍候或调整拍摄位置')
    # Fill at the semantic grid, retaining all visible background pixels exactly.
    size = (mask.shape[1], mask.shape[0])
    small = np.array(image.resize(size, Image.Resampling.BILINEAR).convert('RGB'))
    if mask.any():
        nearest = distance_transform_edt(mask, return_distances=False, return_indices=True)
        filled = small[nearest[0], nearest[1]]
        smoothed = gaussian_filter(filled.astype('float32'), sigma=(2, 2, 0))
        small[mask] = smoothed.clip(0, 255).astype('uint8')[mask]
    # Both recording and navigation encode this same deterministic pixel pipeline.
    processed = image.convert('RGB').copy()
    if mask.any():
        fill = Image.fromarray(small).resize(image.size, Image.Resampling.BILINEAR)
        full_mask = Image.fromarray(mask.astype('uint8') * 255).resize(image.size, Image.Resampling.NEAREST)
        processed.paste(fill, (0, 0), full_mask)
    return processed, ratio


def jpeg_base64(image):
    stream = BytesIO()
    image.save(stream, format='JPEG', quality=88)
    return base64.b64encode(stream.getvalue()).decode('ascii')
