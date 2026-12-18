package com.seaway.guideassistant.naviindoor.runtime

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.util.Size
import androidx.camera.core.*
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import androidx.exifinterface.media.ExifInterface
import androidx.lifecycle.LifecycleOwner
import java.io.ByteArrayOutputStream
import java.io.ByteArrayInputStream
import java.util.concurrent.Executor

data class OutdoorCameraFrame(val bytes: ByteArray, val capturedAt: Long)

data class NavigationFrame(
    val upright: ByteArray,
    val matching: ByteArray,
    val width: Int,
    val height: Int,
    val exifRotation: Int,
    val capturedAt: Long
)

class NaviCamera(private val context: Context, private val owner: LifecycleOwner, private val worker: Executor) {
    val vio = NaviVio(context)
    private var provider: ProcessCameraProvider? = null
    private var preview: Preview? = null
    private var capture: ImageCapture? = null
    private var captureView: PreviewView? = null
    private var legacyCapture = false
    @Volatile private var generation = 0
    private var analysis: ImageAnalysis? = null
    fun bindOutdoor(view: PreviewView, onFrame: (OutdoorCameraFrame) -> Unit,
                    onReady: () -> Unit, onError: (Throwable) -> Unit) {
        close()
        val token = generation
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (token != generation) return@addListener
            try {
                val p = future.get()
                val live = Preview.Builder().setTargetResolution(Size(720, 1280)).build()
                live.setSurfaceProvider(view.surfaceProvider)
                val shot = ImageCapture.Builder().setTargetResolution(Size(720, 1280))
                    .setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY).build()
                val analyzerBuilder = ImageAnalysis.Builder().setTargetResolution(Size(640, 480))
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                vio.prepare(analyzerBuilder, CameraSelector.DEFAULT_BACK_CAMERA.filter(p.availableCameraInfos).first())
                val analyzer = analyzerBuilder.build()
                var lastAt = -1L
                analyzer.setAnalyzer(worker) { frame ->
                    try {
                        if (token != generation) return@setAnalyzer
                        vio.onImage(frame)
                        val at = vio.captureTime(frame)
                        if (token == generation && (lastAt < 0 || at - lastAt >= 500)) {
                            lastAt = at
                            val original = frame.toBitmap()
                            val matrix = Matrix().apply { postRotate(frame.imageInfo.rotationDegrees.toFloat()) }
                            val upright = Bitmap.createBitmap(original, 0, 0, original.width, original.height, matrix, true)
                            val bytes = ByteArrayOutputStream().use {
                                upright.compress(Bitmap.CompressFormat.JPEG, 85, it); it.toByteArray()
                            }
                            if (upright !== original) upright.recycle()
                            original.recycle()
                            ContextCompat.getMainExecutor(context).execute {
                                if (token == generation) onFrame(OutdoorCameraFrame(bytes, at))
                            }
                        }
                    } catch (error: Exception) {
                        ContextCompat.getMainExecutor(context).execute { if (token == generation) onError(error) }
                    } finally { frame.close() }
                }
                p.bindToLifecycle(owner, CameraSelector.DEFAULT_BACK_CAMERA, live, shot, analyzer)
                provider = p; preview = live; capture = shot; captureView = view; analysis = analyzer
                onReady()
            } catch (error: Exception) { vio.close(); onError(error) }
        }, ContextCompat.getMainExecutor(context))
    }
    fun bind(view: PreviewView, onReady: () -> Unit, onError: (Throwable) -> Unit) {
        bind(view, false, onReady, onError)
    }
    fun bind(view: PreviewView, legacy: Boolean, onReady: () -> Unit, onError: (Throwable) -> Unit) {
        close()
        val token = generation
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (token != generation) return@addListener
            try {
                val p = future.get()
                val previewBuilder = Preview.Builder()
                val captureBuilder = ImageCapture.Builder()
                if (legacy) {
                    val selector = ResolutionSelector.Builder().setResolutionStrategy(
                        ResolutionStrategy(Size(720, 480), ResolutionStrategy.FALLBACK_RULE_CLOSEST_LOWER_THEN_HIGHER)
                    ).build()
                    previewBuilder.setResolutionSelector(selector)
                    captureBuilder.setResolutionSelector(selector)
                } else {
                    previewBuilder.setTargetResolution(Size(720, 1280))
                    captureBuilder.setTargetResolution(Size(720, 1280))
                }
                val live = previewBuilder.build()
                live.setSurfaceProvider(view.surfaceProvider)
                val shot = captureBuilder.setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY)
                    .apply { if (!legacy) setJpegQuality(85) }.build()
                val analyzerBuilder = ImageAnalysis.Builder().setTargetResolution(Size(640, 480))
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                vio.prepare(analyzerBuilder, CameraSelector.DEFAULT_BACK_CAMERA.filter(p.availableCameraInfos).first())
                val analyzer = analyzerBuilder.build()
                analyzer.setAnalyzer(worker) { frame ->
                    try { if (token == generation) vio.onImage(frame) }
                    finally { frame.close() }
                }
                p.bindToLifecycle(owner, CameraSelector.DEFAULT_BACK_CAMERA, live, shot, analyzer)
                provider = p; preview = live; capture = shot; captureView = view; legacyCapture = legacy; analysis = analyzer
                onReady()
            } catch (e: Exception) { vio.close(); onError(e) }
        }, ContextCompat.getMainExecutor(context))
    }
    fun take(onResult: (ByteArray) -> Unit, onError: (Throwable) -> Unit) {
        takeNavigation({ onResult(it.upright) }, onError)
    }
    fun takeNavigation(onResult: (NavigationFrame) -> Unit, onError: (Throwable) -> Unit) {
        val shot = capture ?: return onError(IllegalStateException("相机正在准备，请稍后重试"))
        val token = generation
        val legacy = legacyCapture
        captureView?.display?.let { shot.targetRotation = it.rotation }
        shot.takePicture(worker, object: ImageCapture.OnImageCapturedCallback() {
            override fun onCaptureSuccess(image: ImageProxy) {
                try {
                    val capturedAt = vio.captureTime(image)
                    val original = ByteArray(image.planes[0].buffer.remaining()).also { image.planes[0].buffer.get(it) }
                    val decoded = BitmapFactory.decodeByteArray(original, 0, original.size) ?: error("无法读取相机画面")
                    val exif = ExifInterface(ByteArrayInputStream(original))
                    val width = decoded.width
                    val height = decoded.height
                    val rotation = image.imageInfo.rotationDegrees
                    fun pack(bitmap: Bitmap) = ByteArrayOutputStream().use { stream ->
                        check(bitmap.compress(Bitmap.CompressFormat.JPEG, 85, stream))
                        stream.toByteArray()
                    }
                    val legacyBytes = if (legacy) {
                        val packed = pack(decoded)
                        if (packed.size < original.size) packed else original
                    } else null
                    val matrix = Matrix().apply {
                        if (exif.isFlipped) postScale(-1f, 1f)
                        postRotate(rotation.toFloat())
                    }
                    val rotated = Bitmap.createBitmap(decoded, 0, 0, decoded.width, decoded.height, matrix, true)
                    val bytes = pack(rotated)
                    if (rotated !== decoded) rotated.recycle()
                    decoded.recycle()
                    ContextCompat.getMainExecutor(context).execute {
                        if (token == generation) onResult(NavigationFrame(bytes, legacyBytes ?: bytes, width, height, rotation, capturedAt))
                    }
                } catch (e: Exception) { ContextCompat.getMainExecutor(context).execute { if (token == generation) onError(e) } }
                finally { image.close() }
            }
            override fun onError(exception: ImageCaptureException) {
                ContextCompat.getMainExecutor(context).execute { if (token == generation) onError(exception) }
            }
        })
    }
    fun close() {
        generation++
        analysis?.clearAnalyzer()
        vio.close()
        val owned = listOfNotNull(preview, capture, analysis)
        if (owned.isNotEmpty()) provider?.unbind(*owned.toTypedArray())
        preview = null; capture = null; analysis = null; provider = null; captureView = null
    }
}
