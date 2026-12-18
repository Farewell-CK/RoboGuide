"""Versioned static-scene features. Existing raw endpoints and embeddings retain their meaning."""
import base64
from io import BytesIO
import os
import threading
import time
import requests
from PIL import Image
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

PROFILE = 'person-fill-v1'
BASE = os.environ.get('NAVI_PERSON_MASK_BASE', 'http://127.0.0.1:8003')
router = APIRouter()
lock = threading.Lock()
encoder = None
raw_encoder = None


def process(data, profile, preview, geometry=False):
    if profile not in (PROFILE, "static-local-v2", "raw-v1"):
        raise HTTPException(400, 'Unsupported feature profile')
    if not lock.acquire(blocking=False):
        raise HTTPException(429, 'Previous scene frame still running')
    try:
        started = time.perf_counter()
        response = requests.post(BASE + '/person-frame', files={'file': ('frame.jpg', data, 'image/jpeg')}, data={'mask_only':str(profile != PROFILE).lower()}, timeout=(.4, 2.5))
        if response.status_code != 200:
            message = response.json().get('detail', '行人处理暂不可用')
            raise HTTPException(response.status_code, message)
        result = response.json()
        if result.get('profile') != PROFILE:
            raise HTTPException(503, 'Person processing profile mismatch')
        image_data = base64.b64decode(result['image_base64'], validate=True)
        with Image.open(BytesIO(image_data if profile == PROFILE else data)) as image:
            vector = encoder(image.convert('RGB'))
        output = dict(embedding=vector, dimensions=len(vector), profile=profile,
                      person_ratio=result['person_ratio'], person_processing=True,
                      processing_ms=round((time.perf_counter() - started) * 1000))
        if preview:
            output['image_base64'] = result['image_base64'] if profile == PROFILE else base64.b64encode(data).decode('ascii')
        if geometry:
            output['mask_base64'] = result['mask_base64']
            output['geometry_mask_profile'] = 'person-exclusion-v1'
        return output
    except requests.RequestException:
        raise HTTPException(503, '行人处理暂不可用，请稍后重试')
    finally:
        lock.release()


@router.get('/static-scene/health')
async def health():
    def check():
        try:
            response = requests.get(BASE + '/health', timeout=(.4, 2))
            response.raise_for_status()
            if response.json().get('person_processing_profile') != PROFILE:
                raise HTTPException(503, '行人处理服务尚未就绪')
            return dict(status='healthy', profile=PROFILE, profiles=[PROFILE, 'raw-v1', 'static-local-v2'], method='semantic-exclusion-mask; legacy-fill-profile-preserved')
        except requests.RequestException:
            raise HTTPException(503, '行人处理服务尚未就绪')
    return await run_in_threadpool(check)


@router.post('/encode/static-scene')
async def encode(image: UploadFile = File(...), profile: str = Form(PROFILE), preview: bool = Form(False), geometry: bool = Form(False)):
    try:
        data = await image.read(3 * 1024 * 1024 + 1)
        if not data or len(data) > 3 * 1024 * 1024:
            raise HTTPException(413, 'Frame too large or empty')
        return await run_in_threadpool(process, data, profile, preview, geometry)
    finally:
        await image.close()


@router.post('/encode/navigation')
@router.post('/encode/preprocessed')
async def compatible_encode(image: UploadFile = File(...), profile: str | None = Form(None), preview: bool = Form(False), geometry: bool = Form(False)):
    # Reuse the existing externally routed URLs. Old clients retain exactly the raw encoder.
    if profile is not None:
        return await encode(image, profile, preview, geometry)
    try:
        return await raw_encoder(image)
    finally:
        await image.close()
