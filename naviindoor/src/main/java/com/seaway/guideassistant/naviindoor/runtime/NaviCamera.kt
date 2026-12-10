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
import java.io.File
import java.util.concurrent.Executor

data class NavigationFrame(
    val upright: ByteArray,
    val matching: ByteArray,
    val width: Int,
    val height: Int,
    val exifRotation: Int
)

class NaviCamera(private val context: Context, private val owner: LifecycleOwner, private val worker: Executor) {
    private var provider: ProcessCameraProvider? = null
    private var preview: Preview? = null
    private var capture: ImageCapture? = null
    private var captureView: PreviewView? = null
    private var legacyCapture = false
    private var generation = 0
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
                p.bindToLifecycle(owner, CameraSelector.DEFAULT_BACK_CAMERA, live, shot)
                provider = p; preview = live; capture = shot; captureView = view; legacyCapture = legacy
                onReady()
            } catch (e: Exception) { onError(e) }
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
        val output = File.createTempFile("navi-", ".jpg", context.cacheDir)
        shot.takePicture(ImageCapture.OutputFileOptions.Builder(output).build(), worker, object: ImageCapture.OnImageSavedCallback {
            override fun onImageSaved(result: ImageCapture.OutputFileResults) {
                try {
                    val decoded = BitmapFactory.decodeFile(output.path) ?: error("无法读取相机画面")
                    val exif = ExifInterface(output)
                    val width = decoded.width
                    val height = decoded.height
                    val rotation = exif.rotationDegrees
                    fun pack(bitmap: Bitmap) = ByteArrayOutputStream().use { stream ->
                        check(bitmap.compress(Bitmap.CompressFormat.JPEG, 85, stream))
                        stream.toByteArray()
                    }
                    val legacyBytes = if (legacy) {
                        val original = output.readBytes()
                        val packed = pack(decoded)
                        if (packed.size < original.size) packed else original
                    } else null
                    val matrix = Matrix().apply {
                        if (exif.isFlipped) postScale(-1f, 1f)
                        postRotate(exif.rotationDegrees.toFloat())
                    }
                    val rotated = Bitmap.createBitmap(decoded, 0, 0, decoded.width, decoded.height, matrix, true)
                    val bytes = pack(rotated)
                    if (rotated !== decoded) rotated.recycle()
                    decoded.recycle()
                    ContextCompat.getMainExecutor(context).execute {
                        if (token == generation) onResult(NavigationFrame(bytes, legacyBytes ?: bytes, width, height, rotation))
                    }
                } catch (e: Exception) { ContextCompat.getMainExecutor(context).execute { if (token == generation) onError(e) } }
                finally { output.delete() }
            }
            override fun onError(exception: ImageCaptureException) {
                output.delete()
                ContextCompat.getMainExecutor(context).execute { if (token == generation) onError(exception) }
            }
        })
    }
    fun close() {
        generation++
        val owned = listOfNotNull(preview, capture)
        if (owned.isNotEmpty()) provider?.unbind(*owned.toTypedArray())
        preview = null; capture = null; provider = null; captureView = null
    }
}
