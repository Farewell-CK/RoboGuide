package com.seaway.guideassistant.depth

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Rect
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.os.Process
import android.os.SystemClock
import android.util.Log
import android.view.PixelCopy
import android.view.SurfaceView
import com.elabrador.mobilenavigation.GlassesCamera
import com.elabrador.mobilenavigation.GlassesNavigationFrame
import com.elabrador.mobilenavigation.GlassesPose
import com.elabrador.mobilenavigation.GlassesPoseTracker
import com.elabrador.mobilenavigation.ModelPreparation
import com.elabrador.mobilenavigation.MonocularDepth
import com.elabrador.mobilenavigation.PhoneVisualInertialTracker
import com.elabrador.mobilenavigation.NavigationRecording
import com.elabrador.mobilenavigation.archive.NavigationArchive
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.CompletableFuture
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** Shares the existing VLC surface. At most one copy and one inference are in flight. */
internal class GlassesDepthSampler(context: Context, private val listener: Listener) : AutoCloseable {
    interface Listener {
        fun onObstacleDepth(capturedAt: Long, sectors: FloatArray?, imuTurn: Float = Float.NaN,
                            cameraToInertial: FloatArray? = null)
        fun onDepth(result: MonocularDepth.Result, frame: Long, elapsedMs: Long,
                    projection: Array<IntArray>?, navigationFrame: GlassesNavigationFrame)
        fun onError()
    }

    companion object {
        const val VIDEO_WIDTH = GlassesCamera.VIDEO_WIDTH
        const val VIDEO_HEIGHT = GlassesCamera.VIDEO_HEIGHT
        private const val ARCHIVE_INTERVAL_MILLIS = 1000L
    }

    private val app = context.applicationContext
    private val main = Handler(Looper.getMainLooper())
    private val workerThread = HandlerThread("glasses-monocular-depth", Process.THREAD_PRIORITY_FOREGROUND).apply { start() }
    private val worker = Handler(workerThread.looper)
    private val captureThread = HandlerThread("glasses-video-capture").apply { start() }
    private val captureWorker = Handler(captureThread.looper)
    private val depthBusy = AtomicBoolean(false)
    private var poseTracker: GlassesPoseTracker? = null
    @Volatile private var phoneVins: PhoneVisualInertialTracker? = null
    private var phoneVinsCameraId: String? = null
    private var phoneVinsPictureWidth = 0
    private val phoneImuCalibration by lazy { PhoneImuCalibration.load(app.filesDir) }
    private var poseTrackerFailed = false
    private val bitmap = Bitmap.createBitmap(MonocularDepth.WIDTH, MonocularDepth.HEIGHT, Bitmap.Config.ARGB_8888)
    private var engine: MonocularDepth? = null
    private val modelInput = MonocularDepth.Input()
    private var pending = false
    @Volatile private var generation = 0L
    @Volatile private var closed = false
    private var frameNumber = 0L
    private var archiveSession: String? = null
    private var lastArchivedAt = -ARCHIVE_INTERVAL_MILLIS
    @Volatile private var mappingCapture: MappingCapture? = null
    private val previewPixels = IntArray(MonocularDepth.WIDTH)

    private data class MappingCapture(val directory: File, val endsAt: Long)

    fun startMappingCapture(durationMs: Long) {
        val root = File(app.filesDir, "glasses-mapping")
        check(root.isDirectory || root.mkdirs()) { "Cannot create glasses mapping directory" }
        val directory = File(root, "capture-${System.currentTimeMillis()}")
        check(directory.mkdir()) { "Cannot create glasses mapping capture" }
        mappingCapture = MappingCapture(directory, SystemClock.elapsedRealtime() + durationMs)
        Log.i("GlassesMapping", "capture=${directory.name} duration_ms=$durationMs")
    }

    fun cancelMappingCapture() {
        mappingCapture = null
    }

    fun sample(surface: SurfaceView, focalPx: Float?, projectDepth: Boolean, plan: Boolean, heading: Float): Boolean {
        if (closed || pending || !surface.holder.surface.isValid) return false
        val source = Rect(surface.holder.surfaceFrame)
        if (source.isEmpty) return false
        // LibVLC fits the 4:3 glasses image inside its surface. Exclude any black margins
        // before scaling so the model sees the full image at its original aspect ratio.
        val width = minOf(source.width(), source.height() * MonocularDepth.WIDTH / MonocularDepth.HEIGHT)
        val height = minOf(source.height(), source.width() * MonocularDepth.HEIGHT / MonocularDepth.WIDTH)
        val left = source.left + (source.width() - width) / 2
        val top = source.top + (source.height() - height) / 2
        source.set(left, top, left + width, top + height)
        val requestGeneration = generation
        val capturedAt = SystemClock.elapsedRealtime()
        val frame = ++frameNumber
        val session = NavigationArchive.activeSessionId()
        val mapping = mappingCapture?.takeIf { capturedAt < it.endsAt }
        pending = true
        return try {
            PixelCopy.request(surface, source, bitmap, { status ->
                try {
                    if (status != PixelCopy.SUCCESS || closed || generation != requestGeneration) return@request
                    val scene = sceneSample()
                    val tracked = if (focalPx != null && scene != null) trackFrame(focalPx, capturedAt) else null
                    if (!depthBusy.compareAndSet(false, true)) return@request
                    val pixels = bitmap.copy(Bitmap.Config.ARGB_8888, false)
                    if (pixels == null) {
                        depthBusy.set(false)
                        return@request
                    }
                    if (!worker.post {
                        try {
                            if (closed || generation != requestGeneration) return@post
                            val model = engine ?: openModel().also { engine = it }
                            val recordFrame = focalPx != null && session != null && !NavigationArchive.isClosing(session) &&
                                (session != archiveSession || capturedAt - lastArchivedAt >= ARCHIVE_INTERVAL_MILLIS)
                            val project = projectDepth && focalPx != null && scene != null
                            val pair = plan && focalPx != null && scene != null
                            modelInput.prepare(pixels)
                            val result = model.estimate(modelInput, focalPx,
                                recordFrame || mapping != null || project || pair || tracked != null)
                            val sectors = result.sectorsMeters.takeIf { scene != null }
                            main.post {
                                if (!closed && generation == requestGeneration) {
                                    listener.onObstacleDepth(capturedAt, sectors)
                                }
                            }
                            val depth = result.metricDepth
                            val projection = if (project) depth?.let { GlassesDepthProjection.project(it, focalPx) } else null
                            val rgb = if (pair) copyRgb(pixels) else null
                            val elapsedMs = SystemClock.elapsedRealtime() - capturedAt
                            captureWorker.post deliver@{
                                if (closed || generation != requestGeneration) return@deliver
                                val pose = if (tracked != null && depth != null) addPoseDepth(tracked, depth) else null
                                val navigationFrame = GlassesNavigationFrame(capturedAt, heading, focalPx,
                                    sectors, rgb, depth.takeIf { pair }, pose)
                                main.post {
                                    if (!closed && generation == requestGeneration) {
                                        listener.onDepth(result, frame, elapsedMs, projection, navigationFrame)
                                    }
                                }
                            }
                            if (focalPx != null && depth != null && !closed && generation == requestGeneration) {
                                val archive = recordFrame && !NavigationArchive.isClosing(session)
                                val capture = mapping?.takeIf { it === mappingCapture }
                                if (archive || capture != null) {
                                    NavigationRecording.safe {
                                        val metadata = frameMetadata(focalPx, frame, capturedAt)
                                        val bundle = encodeFrame(pixels, depth, metadata.toString())
                                        if (archive) {
                                            archiveSession = session
                                            lastArchivedAt = capturedAt
                                            NavigationArchive.blobFor(session, "glasses_rgb_depth", "zip", bundle, metadata)
                                        }
                                        if (capture != null) writeMappingFrame(capture.directory, frame, bundle)
                                    }
                                }
                            }
                        } catch (error: Exception) {
                            Log.w("GlassesDepth", "Metric3D failed", error)
                            main.post {
                                if (!closed && generation == requestGeneration) listener.onError()
                            }
                        } finally {
                            pixels.recycle()
                            depthBusy.set(false)
                        }
                    }) {
                        pixels.recycle()
                        depthBusy.set(false)
                    }
                } finally {
                    main.post { pending = false }
                }
            }, captureWorker)
            true
        } catch (_: IllegalArgumentException) {
            pending = false
            false
        }
    }

    fun resetPhoneTracking() {
        generation++
        closePhoneVins()
    }

    private fun closePhoneVins() {
        val vins = phoneVins
        phoneVins = null
        phoneVinsCameraId = null
        phoneVinsPictureWidth = 0
        vins?.close()
    }

    fun phoneProgress(now: Long) = phoneVins?.startupProgress(now)

    fun phonePoseReady(now: Long) = phoneVins?.hasRecentPose(now) == true

    fun onPhoneMotion(gyro: Boolean, timestampNanos: Long, x: Float, y: Float, z: Float) {
        phoneVins?.addMotion(gyro, timestampNanos, x, y, z)
    }

    fun samplePhone(frame: PhoneNavigationCamera.Frame, project: Boolean, navigate: Boolean, plan: Boolean,
                    heading: Float, onPose: (Long, GlassesPose?, Float) -> Unit,
                    submitMapping: ((GlassesNavigationFrame, CompletableFuture<FloatArray>) -> Unit)?) {
        if (closed) return
        val tracking = frame.vinsImage
        val intrinsics = tracking.calibration
        if (phoneVins != null &&
            (phoneVinsCameraId != frame.cameraId || phoneVinsPictureWidth != intrinsics.width)) resetPhoneTracking()
        val requestGeneration = generation
        // Warm the same calibrated tracker while the rear-camera preview is visible.
        // Only captures from an active navigation session may enter semantic mapping.
        val vins = phoneVins ?: PhoneVisualInertialTracker(intrinsics.fx, intrinsics.fy,
            intrinsics.cx + tracking.imageLeft, intrinsics.cy, tracking.imageLeft, tracking.imageLeft + intrinsics.width,
            phoneImuCalibration?.forFrame(frame), onRestart = { at ->
                main.post {
                    if (!closed && generation == requestGeneration) onPose(at, null, Float.NaN)
                }
            }) { at, pose, poseHeading ->
            main.post {
                if (!closed && generation == requestGeneration && phoneVins?.isCurrent(pose) == true) {
                    onPose(at, pose, poseHeading)
                }
            }
        }.also {
            phoneVinsCameraId = frame.cameraId
            phoneVinsPictureWidth = intrinsics.width
            phoneVins = it
        }
        val captureGeneration = vins.generation
        vins.addFrame(tracking.gray, frame.capturedAt, heading, frame.recordingSegment)
        if (depthBusy.compareAndSet(false, true)) {
            val number = ++frameNumber
            val mappingTracker = vins.takeIf { navigate && plan }
            val pendingDepth = if (mappingTracker != null && submitMapping != null)
                CompletableFuture<FloatArray>() else null
            if (!worker.post {
                runPhoneDepth(frame, requestGeneration, number, project, mappingTracker,
                    captureGeneration, heading, pendingDepth)
            }) {
                depthBusy.set(false)
                return
            }
            if (pendingDepth != null && submitMapping != null) {
                submitMapping(GlassesNavigationFrame(frame.capturedAt, heading, frame.focal, null,
                    null, null, null, frame.cx, frame.cy, frame.focalY,
                    mappingTracker, captureGeneration, frame.recordingSegment,
                    frame.cameraFrameNumber, frame.captureNanos, frame.colors), pendingDepth)
            }
        }
    }

    private fun runPhoneDepth(frame: PhoneNavigationCamera.Frame, requestGeneration: Long,
                              number: Long, project: Boolean, vins: PhoneVisualInertialTracker?,
                              captureGeneration: Long, heading: Float, pendingDepth: CompletableFuture<FloatArray>?) {
        try {
            if (closed || generation != requestGeneration) return
            val startedAt = SystemClock.elapsedRealtime()
            val model = engine ?: openModel().also { engine = it }
            val result = model.estimatePhone(frame.colors, frame.focal, project || vins != null,
                frame.imageLeft, frame.imageRight)
            val publishedAt = SystemClock.elapsedRealtime()
            main.post {
                if (!closed && generation == requestGeneration) {
                    listener.onObstacleDepth(frame.capturedAt, result.sectorsMeters, frame.imuTurn, frame.cameraToInertial)
                    Log.d("PhoneDepthTiming", "frame=$number before_model_ms=${startedAt - frame.capturedAt}" +
                        " model_and_prepare_ms=${publishedAt - startedAt}" +
                        " callback_ms=${SystemClock.elapsedRealtime() - publishedAt}")
                }
            }
            val depth = result.metricDepth
            if (!closed && generation == requestGeneration) pendingDepth?.complete(depth)
            val projection = if (project) depth?.let {
                GlassesDepthProjection.project(it, frame.focal, frame.cx)
            } else null
            val rgb = if (pendingDepth == null && vins != null && depth != null) copyPhoneRgb(frame.colors) else null
            main.post deliver@{
                if (closed || generation != requestGeneration) return@deliver
                val navigation = GlassesNavigationFrame(frame.capturedAt, heading, frame.focal, result.sectorsMeters,
                    rgb, depth.takeIf { rgb != null }, null, frame.cx, frame.cy,
                    frame.focalY, vins, captureGeneration, frame.recordingSegment, frame.cameraFrameNumber, frame.captureNanos)
                val latency = SystemClock.elapsedRealtime() - frame.capturedAt
                listener.onDepth(result, number, latency, projection, navigation)
            }
        } catch (error: Exception) {
            Log.w("PhoneDepth", "Metric3D failed", error)
            main.post { if (!closed && generation == requestGeneration) listener.onError() }
        } finally {
            pendingDepth?.complete(null)
            depthBusy.set(false)
        }
    }

    private fun copyPhoneRgb(colors: IntArray): ByteArray {
        val rgb = ByteArray(colors.size * 3)
        var channel = 0
        for (argb in colors) {
            rgb[channel++] = (argb ushr 16).toByte()
            rgb[channel++] = (argb ushr 8).toByte()
            rgb[channel++] = argb.toByte()
        }
        return rgb
    }

    private fun trackFrame(focalPx: Float, capturedAt: Long): GlassesPoseTracker.Frame? {
        if (poseTrackerFailed) return null
        return try {
            val tracker = poseTracker ?: GlassesPoseTracker().also { poseTracker = it }
            val gray = ByteArray(bitmap.width * bitmap.height)
            var index = 0
            for (row in 0 until bitmap.height) {
                bitmap.getPixels(previewPixels, 0, bitmap.width, 0, row, bitmap.width, 1)
                for (argb in previewPixels) {
                    gray[index++] = (((argb ushr 16 and 255) * 77 + (argb ushr 8 and 255) * 150 +
                        (argb and 255) * 29) ushr 8).toByte()
                }
            }
            tracker.track(gray, focalPx, capturedAt)
        } catch (error: LinkageError) {
            poseTrackerFailed = true
            Log.e("GlassesPose", "OpenCV unavailable", error)
            null
        } catch (error: RuntimeException) {
            Log.w("GlassesPose", "Tracking frame failed", error)
            poseTracker?.reset()
            null
        }
    }

    private fun addPoseDepth(frame: GlassesPoseTracker.Frame, depth: FloatArray) = try {
        poseTracker?.addDepth(frame, depth) ?: frame.pose
    } catch (error: RuntimeException) {
        Log.w("GlassesPose", "Depth anchor failed", error)
        poseTracker?.reset()
        null
    }

    private fun sceneSample(): IntArray? {
        val cols = 16
        val rows = 12
        val sample = IntArray(rows * cols)
        for (r in 0 until rows) {
            val y = (2 * r + 1) * bitmap.height / (2 * rows)
            bitmap.getPixels(previewPixels, 0, bitmap.width, 0, y, bitmap.width, 1)
            for (c in 0 until cols) {
                val pixel = previewPixels[(2 * c + 1) * bitmap.width / (2 * cols)]
                val red = pixel ushr 16 and 255
                val green = pixel ushr 8 and 255
                sample[r * cols + c] = (red * 3 + green * 6 + (pixel and 255)) / 10
            }
        }
        val brightest = sample.maxOrNull() ?: return null
        return sample.takeIf { brightest >= 24 && brightest - sample.minOrNull()!! >= 16 }
    }

    private fun copyRgb(bitmap: Bitmap): ByteArray {
        val rgb = ByteArray(bitmap.width * bitmap.height * 3)
        var index = 0
        val rowPixels = IntArray(bitmap.width)
        for (row in 0 until bitmap.height) {
            bitmap.getPixels(rowPixels, 0, bitmap.width, 0, row, bitmap.width, 1)
            for (argb in rowPixels) {
                rgb[index++] = (argb ushr 16).toByte()
                rgb[index++] = (argb ushr 8).toByte()
                rgb[index++] = argb.toByte()
            }
        }
        return rgb
    }

    private fun frameMetadata(focalPx: Float, frame: Long, capturedAt: Long) = NavigationArchive.json(
        "camera_source", "glasses", "frame", frame, "sample_elapsed_ms", capturedAt,
        "source_width", VIDEO_WIDTH, "source_height", VIDEO_HEIGHT,
        "width", MonocularDepth.WIDTH, "height", MonocularDepth.HEIGHT, "input_fx_px", focalPx,
        "depth_format", "little_endian_float32_m_z", "estimator", "Metric3D")

    private fun encodeFrame(bitmap: Bitmap, depth: FloatArray, metadata: String): ByteArray {
        val depthBytes = ByteBuffer.allocate(depth.size * Float.SIZE_BYTES).order(ByteOrder.LITTLE_ENDIAN)
        depthBytes.asFloatBuffer().put(depth)
        val encoded = ByteArrayOutputStream()
        ZipOutputStream(encoded).use { zip ->
            zip.putNextEntry(ZipEntry("metadata.json"))
            zip.write(metadata.toByteArray(Charsets.UTF_8))
            zip.closeEntry()
            zip.putNextEntry(ZipEntry("rgb.jpg"))
            check(bitmap.compress(Bitmap.CompressFormat.JPEG, 85, zip)) { "Cannot encode glasses RGB frame" }
            zip.closeEntry()
            zip.putNextEntry(ZipEntry("depth.f32"))
            zip.write(depthBytes.array())
            zip.closeEntry()
        }
        return encoded.toByteArray()
    }

    private fun writeMappingFrame(directory: File, frame: Long, bundle: ByteArray) {
        val partial = File.createTempFile("frame-", ".partial", directory)
        try {
            partial.writeBytes(bundle)
            val target = File(directory, "frame-${frame.toString().padStart(6, '0')}.zip")
            check(partial.renameTo(target)) { "Cannot save glasses mapping frame" }
        } finally {
            partial.delete()
        }
    }

    fun invalidate() {
        generation++
        closePhoneVins()
        captureWorker.post { poseTracker?.reset() }
    }

    private fun openModel(): MonocularDepth {
        val override = File(app.filesDir, "glasses-depth")
        val trunkOverride = File(override, "trunk.plan")
        val tailOverride = File(override, "tail.onnx")
        val cache = ModelPreparation.cache(File(app.codeCacheDir, "metric3d-npu"), app.noBackupFilesDir)
        if (trunkOverride.exists() || tailOverride.exists()) {
            require(trunkOverride.isFile && tailOverride.isFile) { "Metric3D requires both trunk.plan and tail.onnx" }
            return MonocularDepth(trunkOverride, tailOverride, cache, calibratePhoneDepth = false)
        }
        val installTime = app.packageManager.getPackageInfo(app.packageName, 0).lastUpdateTime
        val assets = File(app.cacheDir, "metric3d-$installTime").apply { mkdirs() }
        return MonocularDepth(copyAsset("trunk.plan", assets), copyAsset("tail.onnx", assets), cache)
    }

    private fun copyAsset(name: String, directory: File): File {
        val cached = File(directory, name)
        if (cached.isFile) return cached
        val partial = File.createTempFile("metric3d-", ".partial", directory)
        try {
            app.assets.open("glasses-depth/$name").use { input ->
                partial.outputStream().use { input.copyTo(it) }
            }
            check(partial.renameTo(cached)) { "Cannot install bundled Metric3D model" }
        } finally {
            partial.delete()
        }
        return cached
    }

    override fun close() {
        closed = true
        invalidate()
        captureWorker.post {
            poseTracker?.close()
            captureThread.quitSafely()
        }
        worker.post {
            engine?.close()
            workerThread.quitSafely()
        }
    }
}
